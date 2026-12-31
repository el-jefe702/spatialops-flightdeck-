"""Comprehensive verification tests for multi-tenant n8n isolation, lock/path namespacing,
API-mediated ingress, and CI drift/guard checks.
"""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
N8N_DIR = REPO_ROOT / "n8n"

sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import app as flightdeck_app  # noqa: E402
import check_n8n_drift  # noqa: E402
import integrations  # noqa: E402
import lint_n8n_workflows  # noqa: E402


def _load_wf(filename: str) -> dict[str, Any]:
    return json.loads((N8N_DIR / filename).read_text(encoding="utf-8"))


def _get_node(wf: dict[str, Any], name: str) -> dict[str, Any]:
    for node in wf["nodes"]:
        if node.get("name") == name:
            return node
    raise AssertionError(f"Node {name!r} not found in {wf.get('name')}")


def _run_code_node(
    js_code: str,
    items: list[dict[str, Any]],
    *,
    named_nodes: dict[str, list[dict[str, Any]]] | None = None,
    execution_id: str = "exec-test-001",
) -> list[dict[str, Any]]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    nodes_map = named_nodes or {}
    harness = (
        "const inputItems = JSON.parse(process.argv[1]).map(j => ({ json: j }));\n"
        "const namedNodes = JSON.parse(process.argv[2]);\n"
        "const $input = { all: () => inputItems, first: () => inputItems[0] };\n"
        "const $execution = { id: process.argv[3] };\n"
        "const $ = (name) => {\n"
        "  const arr = (namedNodes[name] || []).map(j => ({ json: j }));\n"
        "  return { all: () => arr, first: () => arr[0], item: arr[0] };\n"
        "};\n"
        "const fn = new Function('$input', '$', '$execution', " + json.dumps(js_code) + ");\n"
        "const out = fn($input, $, $execution);\n"
        "process.stdout.write(JSON.stringify(out.map(x => x.json)));\n"
    )
    proc = subprocess.run(
        [node_bin, "-e", harness, json.dumps(items), json.dumps(nodes_map), execution_id],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())
    return json.loads(proc.stdout)


def _run_isolation_guard(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    guard_wf = _load_wf("WF_Common_Isolation_Guard.json")
    guard_js = _get_node(guard_wf, "Normalize & Enforce Fail-Closed Isolation")["parameters"]["jsCode"]
    return _run_code_node(guard_js, items)


def _eval_if_node(
    if_node: dict[str, Any],
    item: dict[str, Any],
    *,
    named_nodes: dict[str, list[dict[str, Any]]] | None = None,
) -> bool:
    """Evaluate an n8n IF v2.2 node's condition expressions in Node.js."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    nodes_map = named_nodes or {}
    cond_block = if_node["parameters"]["conditions"]
    combinator = cond_block.get("combinator", "and")
    strict = cond_block.get("options", {}).get("typeValidation") == "strict"
    conditions = cond_block.get("conditions", [])

    def _eval_operand(raw: Any) -> Any:
        if not isinstance(raw, str):
            return raw
        stripped = raw.strip()
        if not (stripped.startswith("={{") and stripped.endswith("}}")):
            return raw
        expr = stripped[3:-2].strip()
        harness = (
            "const $json = JSON.parse(process.argv[1]);\n"
            "const namedNodes = JSON.parse(process.argv[2]);\n"
            "const $ = (name) => {\n"
            "  const arr = (namedNodes[name] || []).map(j => ({ json: j }));\n"
            "  return { all: () => arr, first: () => arr[0], item: arr[0] };\n"
            "};\n"
            "const fn = new Function('$json', '$', 'return (' + process.argv[3] + ');');\n"
            "const val = fn($json, $);\n"
            "process.stdout.write(JSON.stringify(val === undefined ? null : val));\n"
        )
        proc = subprocess.run(
            [node_bin, "-e", harness, json.dumps(item), json.dumps(nodes_map), expr],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)

    results: list[bool] = []
    for cond in conditions:
        left_val = _eval_operand(cond["leftValue"])
        right_val = _eval_operand(cond["rightValue"])
        op_type = cond["operator"]["type"]
        op = cond["operator"]["operation"]
        if strict:
            if op_type == "string":
                if not isinstance(left_val, str) or not isinstance(right_val, str):
                    raise TypeError(
                        f"Strict string validation failed: left={left_val!r}, right={right_val!r}"
                    )
            elif op_type == "number":
                if (
                    isinstance(left_val, bool)
                    or not isinstance(left_val, (int, float))
                    or isinstance(right_val, bool)
                    or not isinstance(right_val, (int, float))
                ):
                    raise TypeError(
                        f"Strict number validation failed: left={left_val!r}, right={right_val!r}"
                    )
            elif op_type == "boolean":
                if not isinstance(left_val, bool) or not isinstance(right_val, bool):
                    raise TypeError(
                        f"Strict boolean validation failed: left={left_val!r}, right={right_val!r}"
                    )
        if op == "equals":
            results.append(left_val is right_val if isinstance(right_val, bool) else left_val == right_val)
        elif op == "lt":
            results.append(left_val < right_val)
        else:
            raise AssertionError(f"Unsupported operator in test helper: {op!r}")
    return all(results) if combinator == "and" else any(results)


# ---------------------------------------------------------------------------
# Acceptance Criterion 2: WF_03_Rev_Invoicer blocks external FieldIT Gmail drafts
# ---------------------------------------------------------------------------
def test_wf03_blocks_external_fieldit_gmail_draft_while_preserving_internal() -> None:
    wf = _load_wf("WF_03_Rev_Invoicer.json")
    guard_js = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    compute_js = _get_node(wf, "Compute Invoice & Draft Payload")["parameters"]["jsCode"]
    if_node = _get_node(wf, "Create Gmail Draft?")

    # IF node must gate against is_external_tenant
    assert "is_external_tenant" in json.dumps(if_node["parameters"]["conditions"])

    # External FieldIT request with create_gmail_draft=True MUST NOT create an internal Gmail draft
    ext_payload = {
        "tenant_id": "tenant-fieldit-99",
        "avenue": "FieldIT",
        "entity": "FieldIT",
        "matter_id": "MAT-20261226-010",
        "gross_amount": 850,
        "to": "customer@external.example",
        "create_gmail_draft": True,
        "isolation": "INTERNAL",
    }
    [guarded] = _run_code_node(guard_js, _run_isolation_guard([ext_payload]))
    assert guarded["is_external_tenant"] is True
    assert guarded["internal_connectors_allowed"] is False
    assert guarded["isolation"] == "CLIENT-ISOLATED"

    [computed] = _run_code_node(compute_js, [guarded])
    assert computed["create_gmail_draft"] is False
    assert computed["gmail_draft_blocked"] is True
    assert computed["email_policy"] == "EXTERNAL_TENANT_GMAIL_BLOCKED"

    # Internal SpatialOps request keeps backward compatibility
    internal_payload = {
        "tenant_id": "spatialops",
        "entity": "SpatialOps, LLC",
        "matter_id": "MAT-20261226-011",
        "gross_amount": 1000,
        "to": "ops@spatialops.example",
        "create_gmail_draft": True,
        "isolation": "INTERNAL",
    }
    [int_guarded] = _run_code_node(guard_js, _run_isolation_guard([internal_payload]))
    [int_computed] = _run_code_node(compute_js, [int_guarded])
    assert int_computed["is_external_tenant"] is False
    assert int_computed["create_gmail_draft"] is True
    assert _eval_if_node(if_node, int_computed) is True


def test_wf03_blocks_internal_tenant_client_isolated_gmail_draft() -> None:
    wf = _load_wf("WF_03_Rev_Invoicer.json")
    guard_js = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    compute_js = _get_node(wf, "Compute Invoice & Draft Payload")["parameters"]["jsCode"]
    if_node = _get_node(wf, "Create Gmail Draft?")

    assert "isolation === 'INTERNAL'" in json.dumps(if_node["parameters"]["conditions"])

    for payload in (
        {
            "tenant_id": "spatialops",
            "entity": "SpatialOps, LLC",
            "matter_id": "MAT-20261226-012",
            "gross_amount": 1200,
            "to": "client@isolated.example",
            "create_gmail_draft": True,
            "isolation": "CLIENT_ISOLATED",
        },
        {
            "tenant_id": "slcreations",
            "entity": "SLCreations, LLC",
            "matter_id": "MAT-20261226-013",
            "gross_amount": 450,
            "to": "client@isolated.example",
            "create_gmail_draft": True,
            "isolation": "CLIENT-ISOLATED",
        },
        {
            "tenant_id": "defiant-fungi",
            "entity": "Defiant Fungi",
            "matter_id": "MAT-20261226-014",
            "gross_amount": 300,
            "to": "client@isolated.example",
            "create_gmail_draft": True,
        },
    ):
        [guarded] = _run_code_node(guard_js, _run_isolation_guard([payload]))
        [computed] = _run_code_node(compute_js, [guarded])
        assert computed["is_external_tenant"] is False
        assert computed["isolation"] == "CLIENT-ISOLATED"
        assert computed["create_gmail_draft"] is False
        assert computed["gmail_draft_blocked"] is True
        assert _eval_if_node(if_node, computed) is False
        # Even if create_gmail_draft were forced True, the IF gate must still fail closed
        assert _eval_if_node(if_node, {**computed, "create_gmail_draft": True}) is False


# ---------------------------------------------------------------------------
# Acceptance Criterion 3: WF_04_Drive_Catalog bypasses internal Drive & SpatialOps_ path
# ---------------------------------------------------------------------------
def test_wf04_bypasses_internal_drive_and_strips_spatialops_path_for_fieldit() -> None:
    wf = _load_wf("WF_04_Drive_Catalog.json")
    guard_js = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    org_js = _get_node(wf, "Drive Org & Dedup Engine")["parameters"]["jsCode"]

    # Verify graph gates Drive Search Matter Folder behind Allow Internal Drive Search?
    org_targets = [
        edge["node"]
        for branch in wf["connections"]["Drive Org & Dedup Engine"]["main"]
        for edge in branch
    ]
    assert "Allow Internal Drive Search?" in org_targets
    assert "Drive Search Matter Folder" not in org_targets

    ext_payload = {
        "tenant_id": "tenant-fieldit-42",
        "avenue": "FieldIT",
        "entity": "FieldIT",
        "matter_id": "MAT-20261226-020",
        "isolation": "INTERNAL",
        "files": ["site-survey.pdf"],
    }
    [guarded] = _run_code_node(guard_js, _run_isolation_guard([ext_payload]))
    [cataloged] = _run_code_node(org_js, [guarded])
    assert cataloged["is_external_tenant"] is True
    assert cataloged["drive_search_allowed"] is False
    assert cataloged["internal_connectors_allowed"] is False
    assert cataloged["isolation"] == "CLIENT-ISOLATED"
    assert cataloged["qdrant_collection"] == "BLOCKED"
    assert "SpatialOps_" not in cataloged["drive_base_path"]
    assert cataloged["drive_base_path"] == "tenants/tenant-fieldit-42/matters/MAT-20261226-020"

    # Internal SpatialOps matter keeps existing internal Drive path
    int_payload = {
        "tenant_id": "spatialops",
        "entity": "SpatialOps, LLC",
        "matter_id": "MAT-20261226-021",
        "isolation": "INTERNAL",
        "files": ["internal-spec.pdf"],
    }
    [int_guarded] = _run_code_node(guard_js, _run_isolation_guard([int_payload]))
    [int_cataloged] = _run_code_node(org_js, [int_guarded])
    assert int_cataloged["is_external_tenant"] is False
    assert int_cataloged["drive_search_allowed"] is True
    assert "SpatialOps_Internal" in int_cataloged["drive_base_path"]
    assert _eval_if_node(_get_node(wf, "Allow Internal Drive Search?"), int_cataloged) is True


def test_wf04_blocks_internal_tenant_client_isolated_drive_search() -> None:
    wf = _load_wf("WF_04_Drive_Catalog.json")
    guard_js = _get_node(wf, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    org_js = _get_node(wf, "Drive Org & Dedup Engine")["parameters"]["jsCode"]
    if_node = _get_node(wf, "Allow Internal Drive Search?")

    assert "isolation === 'INTERNAL'" in json.dumps(if_node["parameters"]["conditions"])

    for iso_payload in (
        {
            "tenant_id": "spatialops",
            "entity": "SpatialOps, LLC",
            "matter_id": "MAT-20261226-022",
            "isolation": "CLIENT_ISOLATED",
            "files": ["client-nda.pdf"],
        },
        {
            "tenant_id": "slcreations",
            "entity": "SLCreations, LLC",
            "matter_id": "MAT-20261226-023",
            "files": ["client-cad.step"],
        },
    ):
        [guarded] = _run_code_node(guard_js, _run_isolation_guard([iso_payload]))
        [cataloged] = _run_code_node(org_js, [guarded])
        assert cataloged["is_external_tenant"] is False
        assert cataloged["isolation"] == "CLIENT-ISOLATED"
        assert cataloged["drive_search_allowed"] is False
        assert "SpatialOps_Client_Isolated" in cataloged["drive_base_path"]
        assert _eval_if_node(if_node, cataloged) is False
        # Even if drive_search_allowed were forced True, the IF gate must still fail closed
        assert _eval_if_node(if_node, {**cataloged, "drive_search_allowed": True}) is False


def test_gmail_triage_fails_closed_to_client_isolated_and_gates_telegram() -> None:
    wf = _load_wf("Gmail_Important_Email_Triage.json")
    classify_js = _get_node(wf, "Classify & Build Intake Envelope")["parameters"]["jsCode"]
    ctx_js = _get_node(wf, "Set Execution Error Context")["parameters"]["jsCode"]
    guard_gate = _get_node(wf, "Isolation Guard Accepted?")
    gate_node = _get_node(wf, "Allow Internal Telegram?")

    # Neither formatted branch may connect directly to Notify Telegram
    for branch_node in ("Format Triage Message", "Format WF_00 Triage Message"):
        targets = [
            edge["node"]
            for branch in wf["connections"][branch_node]["main"]
            for edge in branch
        ]
        assert "Notify Telegram" not in targets
        assert "Allow Internal Telegram?" in targets

    gate_true_targets = [edge["node"] for edge in wf["connections"]["Allow Internal Telegram?"]["main"][0]]
    gate_false_targets = [edge["node"] for edge in wf["connections"]["Allow Internal Telegram?"]["main"][1]]
    assert gate_true_targets == ["Notify Telegram"]
    assert gate_false_targets == []

    def _run_triage_pipeline(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        envelope = _run_code_node(classify_js, [payload])
        [guarded] = _run_isolation_guard(envelope)
        [post_ctx] = _run_code_node(ctx_js, [guarded])
        return guarded, post_ctx

    # 1. Unclassified email (missing tenant_id) is rejected by Isolation Guard and blocked from Telegram
    unclassified_guarded, unclassified = _run_triage_pipeline(
        {"id": "msg-001", "From": "sender@external.example", "Subject": "Urgent update", "snippet": "Please review"}
    )
    assert unclassified_guarded["rejected"] is True
    assert _eval_if_node(guard_gate, unclassified_guarded) is False
    assert unclassified["isolation"] == "CLIENT-ISOLATED"
    assert unclassified["allow_internal_telegram"] is False
    assert _eval_if_node(gate_node, unclassified) is False

    # 2. Internal tenant CLIENT_ISOLATED email does not reach Telegram
    _, isolated_email = _run_triage_pipeline(
        {
            "id": "msg-002",
            "tenant_id": "spatialops",
            "isolation": "CLIENT_ISOLATED",
            "From": "ops@spatialops.example",
            "Subject": "Urgent client notes",
            "snippet": "Confidential client info",
        }
    )
    assert isolated_email["isolation"] == "CLIENT-ISOLATED"
    assert isolated_email["allow_internal_telegram"] is False
    assert _eval_if_node(gate_node, isolated_email) is False

    # 3. FieldIT email is forced to CLIENT-ISOLATED and blocked from Telegram even if claiming INTERNAL
    _, fieldit_email = _run_triage_pipeline(
        {
            "id": "msg-003",
            "tenant_id": "spatialops",
            "isolation": "INTERNAL",
            "From": "dispatch@fieldit.example",
            "Subject": "FieldIT Work Order #442",
            "snippet": "Dispatch technician on site",
        }
    )
    assert fieldit_email["avenue"] == "FieldIT"
    assert fieldit_email["is_fieldit"] is True
    assert fieldit_email["isolation"] == "CLIENT-ISOLATED"
    assert fieldit_email["allow_internal_telegram"] is False
    assert _eval_if_node(gate_node, fieldit_email) is False
    # Spoofed INTERNAL flags with FieldIT avenue must still fail the IF gate
    assert _eval_if_node(
        gate_node,
        {
            "isolation": "INTERNAL",
            "is_external_tenant": False,
            "internal_connectors_allowed": True,
            "allow_internal_telegram": True,
            "avenue": "FieldIT",
        },
    ) is False

    # 4. WhiteLabel email classifies as FieldIT and external through WF_Common_Isolation_Guard
    for wl_field in ("brand", "entity", "avenue"):
        _, wl_email = _run_triage_pipeline(
            {
                "id": f"msg-wl-{wl_field}",
                "tenant_id": "spatialops",
                "isolation": "INTERNAL",
                wl_field: "whitelabel",
                "From": "ops@partner.example",
                "Subject": "Urgent partner check",
                "snippet": "Site update",
            }
        )
        assert wl_email["is_fieldit"] is True
        assert wl_email["is_external_tenant"] is True
        assert wl_email["isolation"] == "CLIENT-ISOLATED"
        assert wl_email["allow_internal_telegram"] is False
        assert _eval_if_node(gate_node, wl_email) is False

    # 5. Explicitly verified internal INTERNAL non-FieldIT email passes the gate
    _, verified_internal = _run_triage_pipeline(
        {
            "id": "msg-004",
            "tenant_id": "spatialops",
            "isolation": "INTERNAL",
            "From": "alerts@spatialops.example",
            "Subject": "Urgent internal server check",
            "snippet": "Disk usage at 85%",
        }
    )
    assert verified_internal["isolation"] == "INTERNAL"
    assert verified_internal["is_external_tenant"] is False
    assert verified_internal["allow_internal_telegram"] is True
    assert _eval_if_node(gate_node, verified_internal) is True


# ---------------------------------------------------------------------------
# Acceptance Criterion 4: Error Alert System blocks external tenant error text from Telegram 7935209535
# ---------------------------------------------------------------------------
def test_error_alert_system_suppresses_external_tenant_telegram_alerts() -> None:
    wf = _load_wf("FlightDeck_Real_Time_Error_Alert_System.json")
    classify_js = _get_node(wf, "Classify Tenant Error Context")["parameters"]["jsCode"]

    # External tenant execution failure
    ext_error = {
        "tenant_id": "tenant-fieldit-77",
        "workflow": {"id": "OG1VuU1FG25wg9hy", "name": "WF_03_Rev_Invoicer"},
        "execution": {
            "id": "exec-9001",
            "lastNodeExecuted": "Compute Invoice & Draft Payload",
            "error": {"message": "SENSITIVE_CLIENT_PII_SSN_123-45-6789"},
        },
    }
    [ext_res] = _run_code_node(classify_js, [ext_error])
    assert ext_res["is_external_tenant"] is True
    assert ext_res["allow_internal_telegram"] is False
    assert ext_res["alertText"] == ""
    assert "SENSITIVE_CLIENT_PII_SSN_123-45-6789" not in json.dumps(ext_res)
    assert ext_res["redacted_event"]["raw_payload_redacted"] is True
    assert ext_res["redacted_event"]["tenant_id"] == "tenant-fieldit-77"

    # Internal workflow failure still formats Telegram HTML alert for chat 7935209535
    int_error = {
        "tenant_id": "spatialops",
        "isolation": "INTERNAL",
        "workflow": {"id": "k4gKKV54CGcuktuG", "name": "WF_01_Lock_Gate_Planner"},
        "execution": {
            "id": "exec-9002",
            "lastNodeExecuted": "Guardrail & Boundary Check",
            "error": {"message": "Upstream timeout <504>"},
        },
    }
    [int_res] = _run_code_node(classify_js, [int_error])
    assert int_res["is_external_tenant"] is False
    assert int_res["isolation"] == "INTERNAL"
    assert int_res["allow_internal_telegram"] is True
    assert "Upstream timeout &lt;504&gt;" in int_res["alertText"]
    assert _eval_if_node(_get_node(wf, "Internal Alert Allowed?"), int_res) is True


def test_error_alert_system_fails_closed_on_standard_errortrigger_and_unverified_payloads() -> None:
    wf = _load_wf("FlightDeck_Real_Time_Error_Alert_System.json")
    classify_js = _get_node(wf, "Classify Tenant Error Context")["parameters"]["jsCode"]
    gate_node = _get_node(wf, "Internal Alert Allowed?")

    # False branch of Internal Alert Allowed? must route to Record Redacted Tenant Error Event
    false_targets = [edge["node"] for edge in wf["connections"]["Internal Alert Allowed?"]["main"][1]]
    assert false_targets == ["Record Redacted Tenant Error Event"]

    secret_err = "SECRET_CLIENT_DB_TOKEN_98765"
    for unverified_payload in (
        # Standard n8n errorTrigger payload without tenant_id or isolation
        {
            "workflow": {"id": "OG1VuU1FG25wg9hy", "name": "WF_03_Rev_Invoicer"},
            "execution": {
                "id": "exec-9010",
                "lastNodeExecuted": "Compute Invoice & Draft Payload",
                "error": {"message": secret_err},
            },
        },
        # Internal tenant_id but missing isolation
        {
            "tenant_id": "spatialops",
            "workflow": {"id": "f0w1yNOJCJuRaUic", "name": "WF_04_Drive_Catalog"},
            "execution": {
                "id": "exec-9011",
                "lastNodeExecuted": "Drive Org & Dedup Engine",
                "error": {"message": secret_err},
            },
        },
        # Internal tenant_id with CLIENT_ISOLATED
        {
            "tenant_id": "slcreations",
            "isolation": "CLIENT_ISOLATED",
            "workflow": {"id": "f0w1yNOJCJuRaUic", "name": "WF_04_Drive_Catalog"},
            "execution": {
                "id": "exec-9012",
                "lastNodeExecuted": "Drive Org & Dedup Engine",
                "error": {"message": secret_err},
            },
        },
        # Missing tenant_id even when isolation claims INTERNAL
        {
            "isolation": "INTERNAL",
            "workflow": {"id": "k4gKKV54CGcuktuG", "name": "WF_01_Lock_Gate_Planner"},
            "execution": {
                "id": "exec-9013",
                "lastNodeExecuted": "Guardrail & Boundary Check",
                "error": {"message": secret_err},
            },
        },
    ):
        [res] = _run_code_node(classify_js, [unverified_payload])
        assert res["allow_internal_telegram"] is False
        assert res["isolation"] == "CLIENT-ISOLATED"
        assert res["alertText"] == ""
        assert secret_err not in json.dumps(res)
        redacted = res["redacted_event"]
        assert redacted["workflow_id"] == unverified_payload["workflow"]["id"]
        assert redacted["workflow_name"] == unverified_payload["workflow"]["name"]
        assert redacted["execution_id"] == unverified_payload["execution"]["id"]
        assert redacted["last_node"] == unverified_payload["execution"]["lastNodeExecuted"]
        assert redacted["raw_payload_redacted"] is True
        assert redacted["internal_telegram_suppressed"] is True
        assert _eval_if_node(gate_node, res) is False


# ---------------------------------------------------------------------------
# Acceptance Criterion 5: Concurrent tenant Redis locks & namespaced compiled PDF paths
# ---------------------------------------------------------------------------
def test_redis_lock_namespaces_per_tenant_and_rejects_invalid_tenant_id() -> None:
    wf = _load_wf("Tier3_Redis_Concurrency_Lock.json")
    init_js = _get_node(wf, "Init Lock State")["parameters"]["jsCode"]

    [lock_a] = _run_code_node(init_js, [{"tenant_id": "tenant-alpha", "job_id": "MAT-20261226-101"}])
    [lock_b] = _run_code_node(init_js, [{"tenant_id": "tenant-beta", "job_id": "MAT-20261226-102"}])
    assert lock_a["lock_key"] == "tier3:lock:tenant-alpha"
    assert lock_b["lock_key"] == "tier3:lock:tenant-beta"
    assert lock_a["lock_key"] != lock_b["lock_key"]

    for bad_tenant in ("", "../other", "tenant:inject", "tenant with space"):
        with pytest.raises(RuntimeError, match="Invalid or missing tenant_id"):
            _run_code_node(init_js, [{"tenant_id": bad_tenant, "job_id": "MAT-20261226-103"}])


def test_dynamic_intake_compiler_namespaces_pdf_paths_and_blocks_traversal() -> None:
    wf = _load_wf("Dynamic_Intake_Compiler.json")
    norm_js = _get_node(wf, "Normalize Tier 1 Isolation")["parameters"]["jsCode"]
    merge_js = _get_node(wf, "Merge Intake JSON")["parameters"]["jsCode"]

    t1_a = {
        "Tenant ID": "tenant-alpha",
        "Job ID": "MAT-20261226-201",
        "Entity": "FieldIT",
        "Isolation Classification": "INTERNAL",
        "Project Title": "Alpha Site",
    }
    t1_b = {
        "Tenant ID": "tenant-beta",
        "Job ID": "MAT-20261226-201",
        "Entity": "FieldIT",
        "Isolation Classification": "INTERNAL",
        "Project Title": "Beta Site",
    }
    norm_a = _run_isolation_guard(_run_code_node(norm_js, [t1_a]))
    norm_b = _run_isolation_guard(_run_code_node(norm_js, [t1_b]))

    [res_a] = _run_code_node(
        merge_js,
        [{"field": "val"}],
        named_nodes={
            "Page 1 - Tier 1 Baseline": [t1_a],
            "Invoke Isolation Guard": norm_a,
        },
    )
    [res_b] = _run_code_node(
        merge_js,
        [{"field": "val"}],
        named_nodes={
            "Page 1 - Tier 1 Baseline": [t1_b],
            "Invoke Isolation Guard": norm_b,
        },
    )
    assert res_a["compiled_pdf"] == "/data/compiled/tenant-alpha/MAT-20261226-201.pdf"
    assert res_b["compiled_pdf"] == "/data/compiled/tenant-beta/MAT-20261226-201.pdf"
    assert res_a["isolation"] == "CLIENT-ISOLATED"
    assert res_a["tenant_id"] == "tenant-alpha"

    # Path traversal attempts must fail closed
    for bad_tenant, bad_job in (
        ("../etc", "MAT-20261226-202"),
        ("tenant-a/../../x", "MAT-20261226-202"),
        ("tenant-a", "../../passwd"),
        ("tenant-a", "job/sub"),
    ):
        with pytest.raises(RuntimeError, match="Invalid (Tenant|Job) ID"):
            _run_code_node(
                merge_js,
                [{}],
                named_nodes={
                    "Page 1 - Tier 1 Baseline": [
                        {
                            "Tenant ID": bad_tenant,
                            "Job ID": bad_job,
                            "Entity": "FieldIT",
                            "Project Title": "Bad",
                        }
                    ]
                },
            )


@pytest.mark.parametrize("token_field", ["brand", "entity"])
def test_whitelabel_token_classified_external_and_isolated_across_workflows(token_field: str) -> None:
    # 1. WF_03_Rev_Invoicer
    wf03 = _load_wf("WF_03_Rev_Invoicer.json")
    wf03_guard_js = _get_node(wf03, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    wf03_compute_js = _get_node(wf03, "Compute Invoice & Draft Payload")["parameters"]["jsCode"]
    wf03_payload = {
        "tenant_id": "spatialops",
        "matter_id": "MAT-20261226-401",
        "isolation": "INTERNAL",
        "gross_amount": 500,
        "to": "ops@spatialops.example",
        "create_gmail_draft": True,
        token_field: "whitelabel",
    }
    [wf03_guarded] = _run_code_node(wf03_guard_js, _run_isolation_guard([wf03_payload]))
    [wf03_computed] = _run_code_node(wf03_compute_js, [wf03_guarded])
    assert wf03_guarded["is_external_tenant"] is True
    assert wf03_guarded["isolated"] is True
    assert wf03_guarded["isolation"] == "CLIENT-ISOLATED"
    assert wf03_guarded["qdrant_collection"] == "BLOCKED"
    assert wf03_computed["is_external_tenant"] is True
    assert wf03_computed["is_fieldit_billing"] is True
    assert wf03_computed["create_gmail_draft"] is False
    assert wf03_computed["gmail_draft_blocked"] is True

    # 2. WF_04_Drive_Catalog
    wf04 = _load_wf("WF_04_Drive_Catalog.json")
    wf04_guard_js = _get_node(wf04, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    wf04_org_js = _get_node(wf04, "Drive Org & Dedup Engine")["parameters"]["jsCode"]
    wf04_payload = {
        "tenant_id": "spatialops",
        "matter_id": "MAT-20261226-402",
        "isolation": "INTERNAL",
        "files": ["diagram.pdf"],
        token_field: "whitelabel",
    }
    [wf04_guarded] = _run_code_node(wf04_guard_js, _run_isolation_guard([wf04_payload]))
    [wf04_cataloged] = _run_code_node(wf04_org_js, [wf04_guarded])
    assert wf04_cataloged["is_external_tenant"] is True
    assert wf04_cataloged["isolated"] is True
    assert wf04_cataloged["isolation"] == "CLIENT-ISOLATED"
    assert wf04_cataloged["drive_search_allowed"] is False
    assert wf04_cataloged["qdrant_collection"] == "BLOCKED"

    # 3. Dynamic_Intake_Compiler (delegated to WF_Common_Isolation_Guard)
    compiler = _load_wf("Dynamic_Intake_Compiler.json")
    norm_js = _get_node(compiler, "Normalize Tier 1 Isolation")["parameters"]["jsCode"]
    tier1 = {
        "Tenant ID": "spatialops",
        "Job ID": "MAT-20261226-403",
        "Entity": "whitelabel" if token_field == "entity" else "SpatialOps, LLC",
        "Isolation Classification": "INTERNAL",
        "Project Title": "WhiteLabel Job",
    }
    if token_field == "brand":
        tier1["brand"] = "whitelabel"
    [norm_res] = _run_isolation_guard(_run_code_node(norm_js, [tier1]))
    assert norm_res["is_fieldit"] is True
    assert norm_res["is_external_tenant"] is True
    assert norm_res["isolation"] == "CLIENT-ISOLATED"

    # 4. Gmail_Important_Email_Triage (delegated to WF_Common_Isolation_Guard)
    triage = _load_wf("Gmail_Important_Email_Triage.json")
    triage_cls_js = _get_node(triage, "Classify & Build Intake Envelope")["parameters"]["jsCode"]
    triage_ctx_js = _get_node(triage, "Set Execution Error Context")["parameters"]["jsCode"]
    triage_in: dict[str, Any] = {
        "id": "msg-wl-cross",
        "tenant_id": "spatialops",
        "isolation": "INTERNAL",
        "From": "ops@partner.example",
        "Subject": "Urgent partner update",
        "snippet": "Review requested",
        token_field: "whitelabel",
    }
    [triage_res] = _run_code_node(triage_ctx_js, _run_isolation_guard(_run_code_node(triage_cls_js, [triage_in])))
    assert triage_res["is_fieldit"] is True
    assert triage_res["is_external_tenant"] is True
    assert triage_res["isolation"] == "CLIENT-ISOLATED"
    assert triage_res["allow_internal_telegram"] is False

    # 5. FlightDeck_Real_Time_Error_Alert_System
    err_wf = _load_wf("FlightDeck_Real_Time_Error_Alert_System.json")
    classify_js = _get_node(err_wf, "Classify Tenant Error Context")["parameters"]["jsCode"]
    err_event: dict[str, Any] = {
        "tenant_id": "spatialops",
        token_field: "whitelabel",
        "workflow": {"id": "OG1VuU1FG25wg9hy", "name": "WF_03_Rev_Invoicer"},
        "execution": {
            "id": "exec-wl-1",
            "lastNodeExecuted": "Compute Invoice & Draft Payload",
            "error": {"message": "WHITELABEL_SECRET_PAYLOAD"},
        },
    }
    [err_res] = _run_code_node(classify_js, [err_event])
    assert err_res["is_external_tenant"] is True
    assert err_res["allow_internal_telegram"] is False
    assert err_res["alertText"] == ""
    assert "WHITELABEL_SECRET_PAYLOAD" not in json.dumps(err_res)


# ---------------------------------------------------------------------------
# Acceptance Criterion 6: API-mediated ingress rejects static credential & enforces tenant isolation
# ---------------------------------------------------------------------------
def test_api_n8n_dispatch_enforces_tenant_isolation_and_blocks_static_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))
        ],
    )
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "server-side-token-only")
    monkeypatch.setenv("N8N_BASE_URL", "https://n8n.spatialops.llc")

    sent: list[urllib.request.Request] = []

    class _FakeResp:
        status = 200

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: Any) -> bool:
            return False

        def read(self) -> bytes:
            return b'{"ok":true}'

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=6: (sent.append(req), _FakeResp())[1],
    )

    # 1. Attempting to pass static credential ID gXO4TxzGWO2SBo5R is rejected with 403
    code, resp = flightdeck_app.handle_n8n_dispatch(
        {"X-N8N-Credential-Id": "gXO4TxzGWO2SBo5R"},
        {"tenant_id": "tenant-acme", "workflow": "wf-03-quote"},
    )
    assert code == 403
    assert resp["error"] == "static_n8n_credential_forbidden"
    assert sent == []

    # 2. Missing tenant_id is rejected with 400
    code, resp = flightdeck_app.handle_n8n_dispatch({}, {"workflow": "wf-03-quote"})
    assert code == 400
    assert resp["error"] == "invalid_tenant_id"
    assert sent == []

    # 3. Valid external FieldIT dispatch forces CLIENT-ISOLATED and blocks create_gmail_draft
    code, resp = flightdeck_app.handle_n8n_dispatch(
        {"X-Tenant-Id": "tenant-fieldit-55"},
        {
            "workflow": "wf-03-quote",
            "avenue": "FieldIT",
            "isolation": "INTERNAL",
            "create_gmail_draft": True,
            "matter_id": "MAT-20261226-300",
        },
    )
    assert code == 200
    assert resp["ok"] is True
    assert resp["is_external_tenant"] is True
    assert len(sent) == 1
    assert sent[0].full_url == "https://n8n.spatialops.llc/webhook/wf-03-quote"
    assert sent[0].get_header("X-flightdeck-proxy") == "authenticated-api"
    assert sent[0].get_header("X-tenant-id") == "tenant-fieldit-55"
    dispatched_body = json.loads(sent[0].data.decode("utf-8"))
    assert dispatched_body["tenant_id"] == "tenant-fieldit-55"
    assert dispatched_body["isolation"] == "CLIENT-ISOLATED"
    assert dispatched_body["create_gmail_draft"] is False
    assert dispatched_body["qdrant_768d_indexing"] is False

    # 4. Malformed top-level or nested payload.matter_id is rejected with 400 invalid_matter_id
    sent.clear()
    for bad_payload in (
        {"workflow": "wf-03-quote", "matter_id": "../INVALID-MATTER"},
        {"workflow": "wf-03-quote", "payload": {"matter_id": "../INVALID-MATTER"}},
        {"workflow": "wf-03-quote", "matter_id": "MAT-20261226-300", "payload": {"matter_id": "NOT-CANONICAL"}},
        {"workflow": "wf-03-quote", "matter_id": "NOT-CANONICAL", "payload": {"matter_id": "MAT-20261226-300"}},
        {"workflow": "wf-03-quote", "payload": {"matter_id": 999}},
    ):
        code, resp = flightdeck_app.handle_n8n_dispatch(
            {"X-Tenant-Id": "tenant-fieldit-55"},
            bad_payload,
        )
        assert code == 400, f"Expected 400 for {bad_payload!r}, got {code}: {resp}"
        assert resp["ok"] is False
        assert resp["error"] == "invalid_matter_id"
        assert "message" in resp
    assert sent == []

    # 5. Omitting matter_id, passing whitespace-only matter_id, or passing valid nested matter_id succeeds
    for ok_payload in (
        {"workflow": "wf-03-quote"},
        {"workflow": "wf-03-quote", "matter_id": "   "},
        {"workflow": "wf-03-quote", "payload": {"matter_id": "MAT-20261226-301"}},
    ):
        code, resp = flightdeck_app.handle_n8n_dispatch(
            {"X-Tenant-Id": "tenant-fieldit-55"},
            ok_payload,
        )
        assert code == 200
        assert resp["ok"] is True
    assert len(sent) == 3


def test_integrations_block_gmail_and_drive_for_external_tenant_payloads(tmp_path: Path) -> None:
    pdf = tmp_path / "quote.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{}", encoding="utf-8")

    res_gmail = integrations.create_gmail_draft(
        {"tenant_id": "tenant-acme", "subject": "s", "body": "b", "classification": "INTERNAL"},
        str(pdf),
        isolated=False,
    )
    assert res_gmail["status"] == "BLOCKED"

    res_drive = integrations.sync_drive_catalog(
        {"tenant_id": "tenant-acme", "entity": "FieldIT", "classification": "INTERNAL"},
        str(manifest),
        isolated=False,
    )
    assert res_drive["status"] == "BLOCKED"


# ---------------------------------------------------------------------------
# Acceptance Criterion 7: All 24 tracked workflows pass drift, timeout & HTTP resilience checks
# ---------------------------------------------------------------------------
def test_n8n_drift_check_passes_for_repo_and_fails_on_drift(tmp_path: Path) -> None:
    # Repo n8n/ directory must track all 24 workflows with 0 findings and no root export drift
    assert len(list(N8N_DIR.glob("*.json"))) == 24
    assert len(check_n8n_drift.EXPECTED_WORKFLOW_IDS) == 24
    assert check_n8n_drift.check_n8n_directory(N8N_DIR, repo_root=REPO_ROOT) == []
    assert check_n8n_drift.check_n8n_directory(N8N_DIR) == []
    assert not (REPO_ROOT / "n8n-flightdeck-colab-url-sync.json").exists()

    # Telegram Router Ollama probe must cap timeout at 15000ms with retryOnFail disabled
    router_wf = _load_wf("SpatialOps_FlightDeck_Telegram_Router.json")
    ollama_probe = _get_node(router_wf, "Check Ollama (Sablier)")
    assert ollama_probe["parameters"]["url"] == "http://caddy:11434/api/tags"
    assert ollama_probe["parameters"]["options"]["timeout"] == 15000
    assert ollama_probe["retryOnFail"] is False
    assert ollama_probe["onError"] == "continueRegularOutput"

    # Copy all 24 workflows into an isolated tmp_path/n8n layout
    n8n_copy = tmp_path / "n8n"
    n8n_copy.mkdir()
    for src in N8N_DIR.glob("*.json"):
        (n8n_copy / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    assert check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path) == []

    # Introduce drift:
    # 1. Missing billing workflow + missing core workflow
    (n8n_copy / "WF_Billing_Stripe_Webhook.json").unlink()
    (n8n_copy / "WF_04_Drive_Catalog.json").unlink()
    # 2. Drifted root n8n-*.json workflow export
    (tmp_path / "n8n-flightdeck-colab-url-sync.json").write_text("{}", encoding="utf-8")
    # 3. Leaked live credential ID aU4jDp80s2oqIVR3
    wf03_tmp = n8n_copy / "WF_03_Rev_Invoicer.json"
    wf03_tmp.write_text(
        wf03_tmp.read_text(encoding="utf-8").replace(
            "WF_03_Rev_Invoicer",
            "WF_03_Rev_Invoicer aU4jDp80s2oqIVR3",
        ),
        encoding="utf-8",
    )
    # 4. Ollama HTTP timeout exceeding 15000ms
    router_tmp = n8n_copy / "SpatialOps_FlightDeck_Telegram_Router.json"
    router_data = json.loads(router_tmp.read_text(encoding="utf-8"))
    for node in router_data["nodes"]:
        if node.get("name") == "Check Ollama (Sablier)":
            node["parameters"]["options"]["timeout"] = 180000
    router_tmp.write_text(json.dumps(router_data, indent=2), encoding="utf-8")

    findings = check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path)
    rules = {f["rule"] for f in findings}
    assert "missing-live-workflow" in rules
    assert "root-level-workflow-export" in rules
    assert "leaked-credential-id" in rules
    assert "ollama-timeout-exceeded" in rules

    missing_messages = [f["message"] for f in findings if f["rule"] == "missing-live-workflow"]
    assert any("WF_Billing_Stripe_Webhook" in msg for msg in missing_messages)
    assert any("f0w1yNOJCJuRaUic" in msg for msg in missing_messages)
    cred_messages = [f["message"] for f in findings if f["rule"] == "leaked-credential-id"]
    assert any("aU4jDp80s2oqIVR3" in msg for msg in cred_messages)


def test_n8n_drift_check_catches_duplicate_helpers_and_whitelabel_drift(tmp_path: Path) -> None:
    for src in N8N_DIR.glob("*.json"):
        (tmp_path / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    # 1. Inject duplicate helper into WF_01_Lock_Gate_Planner.json
    wf01_path = tmp_path / "WF_01_Lock_Gate_Planner.json"
    wf01_data = json.loads(wf01_path.read_text(encoding="utf-8"))
    for node in wf01_data["nodes"]:
        if node.get("name") == "Guardrail & Boundary Check":
            node["parameters"]["jsCode"] = (
                "function unwrapPayload(raw) { return raw; }\n" + node["parameters"]["jsCode"]
            )
    wf01_path.write_text(json.dumps(wf01_data, indent=2), encoding="utf-8")

    # 2. Omit 'whitelabel' and drift isFieldItToken predicate in FlightDeck_Real_Time_Error_Alert_System.json
    err_path = tmp_path / "FlightDeck_Real_Time_Error_Alert_System.json"
    err_text = err_path.read_text(encoding="utf-8")
    err_text = err_text.replace("'whitelabel',", "")
    err_text = err_text.replace(
        "return FIELDIT_NORMALIZED_TOKENS.has(norm);",
        "return FIELDIT_NORMALIZED_TOKENS.has(norm) || norm.includes('fieldit');",
    )
    err_path.write_text(err_text, encoding="utf-8")

    # 3. Reintroduce INTERNAL_TENANT_IDS and drop Invoke Isolation Guard ref in Dynamic_Intake_Compiler.json
    comp_path = tmp_path / "Dynamic_Intake_Compiler.json"
    comp_data = json.loads(comp_path.read_text(encoding="utf-8"))
    for node in comp_data["nodes"]:
        if node.get("name") == "Merge Intake JSON":
            node["parameters"]["jsCode"] = (
                "const INTERNAL_TENANT_IDS = new Set(['spatialops']);\n"
                + node["parameters"]["jsCode"].replace("Invoke Isolation Guard", "Other Node")
            )
    comp_path.write_text(json.dumps(comp_data, indent=2), encoding="utf-8")

    # 4. Inject forbidden duplicate helpers into the other four guard-calling workflows
    for fname, node_name, snippet in (
        ("Gmail_Important_Email_Triage.json", "Classify & Build Intake Envelope", "const isFalseFlag = (v) => v === false;\n"),
        ("WF_00_Intake_Router.json", "Normalize & Validate Intake", "const normalizeIso = (v) => String(v || '');\n"),
        ("SpatialOps_FlightDeck_Assistant.json", "Normalize Intake Payload", "function isFieldItToken(v) { return false; }\n"),
        ("SpatialOps_FlightDeck_Telegram_Router.json", "Parse Command", "const FIELDIT_NORMALIZED_TOKENS = new Set(['fieldit']);\n"),
    ):
        wf_path = tmp_path / fname
        wf_data = json.loads(wf_path.read_text(encoding="utf-8"))
        for node in wf_data["nodes"]:
            if node.get("name") == node_name:
                node["parameters"]["jsCode"] = snippet + node["parameters"]["jsCode"]
        wf_path.write_text(json.dumps(wf_data, indent=2), encoding="utf-8")

    findings = check_n8n_drift.check_n8n_directory(tmp_path)
    rules = {f["rule"] for f in findings}
    rules_by_source = {(f["rule"], f["source"]) for f in findings}
    assert "downstream-duplicate-isolation-helper" in rules
    assert "standalone-fieldit-tokens-drift" in rules
    assert "standalone-fieldit-predicate-drift" in rules
    assert "compiler-duplicate-isolation-helper" in rules
    assert "compiler-missing-tier1-isolation-ref" in rules
    for fname in (
        "Dynamic_Intake_Compiler.json",
        "Gmail_Important_Email_Triage.json",
        "WF_00_Intake_Router.json",
        "SpatialOps_FlightDeck_Assistant.json",
        "SpatialOps_FlightDeck_Telegram_Router.json",
    ):
        assert ("guard-caller-duplicate-isolation-helper", fname) in rules_by_source


def test_tier3_redis_lock_uses_onerror_instead_of_legacy_continue_on_fail() -> None:
    wf = _load_wf("Tier3_Redis_Concurrency_Lock.json")
    worker_node = _get_node(wf, "Call Tier 3 Worker")
    assert "continueOnFail" not in worker_node
    assert worker_node.get("onError") == "continueRegularOutput"
    assert worker_node.get("retryOnFail") is True
    assert worker_node["parameters"].get("authentication") == "genericCredentialType"
    assert worker_node["parameters"].get("genericAuthType") == "httpHeaderAuth"
    assert "credentials" not in worker_node
    assert worker_node["parameters"].get("sendHeaders") is True
    headers = worker_node["parameters"]["headerParameters"]["parameters"]
    assert any(h.get("name") == "Accept" and "application/json" in str(h.get("value")) for h in headers)
    assert any(h.get("name") == "X-Tenant-Id" and "tenant_id" in str(h.get("value")) for h in headers)

    acquire_node = _get_node(wf, "Redis Acquire Lock (SET NX EX)")
    assert "continueOnFail" not in acquire_node
    assert acquire_node.get("onError") == "continueRegularOutput"

    for node_name in ("Verify Lock Ownership", "Redis Release Lock (Atomic Lua CAS)"):
        rnode = _get_node(wf, node_name)
        assert "continueOnFail" not in rnode
        assert rnode.get("onError") == "continueRegularOutput"
        assert rnode.get("retryOnFail") is True
        assert rnode.get("maxTries") == 2


def test_dynamic_intake_compiler_targets_stage02c_compile_and_preserves_isolation() -> None:
    wf = _load_wf("Dynamic_Intake_Compiler.json")
    merge_js = _get_node(wf, "Merge Intake JSON")["parameters"]["jsCode"]
    assert "http://host.docker.internal:8726/api/stage02c/compile" in merge_js
    assert "/api/jobs/compile" not in merge_js

    [merged] = _run_code_node(
        merge_js,
        [{"Primary Material & Finish": "6061-T6"}],
        named_nodes={
            "Page 1 - Tier 1 Baseline": [
                {
                    "Tenant ID": "tenant-acme",
                    "Job ID": "MAT-20261230-001",
                    "Entity": "FieldIT-WhiteLabel",
                    "Project Title": "Bracket Assembly",
                }
            ],
            "Invoke Isolation Guard": [
                {
                    "tenant_id": "tenant-acme",
                    "job_id": "MAT-20261230-001",
                    "entity": "FieldIT-WhiteLabel",
                    "is_fieldit": True,
                    "is_external_tenant": True,
                    "isolation": "CLIENT-ISOLATED",
                    "qdrant_768d_indexing": False,
                    "allow_qdrant_768d": False,
                }
            ],
        },
    )
    assert merged["target_url"] == "http://host.docker.internal:8726/api/stage02c/compile"
    assert merged["tenant_id"] == "tenant-acme"
    assert merged["matter_id"] == "MAT-20261230-001"
    assert merged["entity"] == "FieldIT-WhiteLabel"
    assert merged["isolation"] == "CLIENT-ISOLATED"
    assert merged["qdrant_768d_indexing"] is False
    assert merged["allow_qdrant_768d"] is False


def test_drift_check_catches_tier3_auth_redis_and_compiler_route_regressions(tmp_path: Path) -> None:
    def _copy_n8n(dest: Path) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        for src in N8N_DIR.glob("*.json"):
            (dest / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        return dest

    # 1. Missing httpHeaderAuth on Call Tier 3 Worker
    case1 = _copy_n8n(tmp_path / "case1_missing_auth")
    tier3_path = case1 / "Tier3_Redis_Concurrency_Lock.json"
    tier3 = json.loads(tier3_path.read_text(encoding="utf-8"))
    worker = _get_node(tier3, "Call Tier 3 Worker")
    worker["parameters"].pop("authentication", None)
    worker["parameters"].pop("genericAuthType", None)
    tier3_path.write_text(json.dumps(tier3, indent=2), encoding="utf-8")
    rules1 = {(f["rule"], f["source"]) for f in check_n8n_drift.check_n8n_directory(case1)}
    assert ("tier3-worker-missing-http-header-auth", "Tier3_Redis_Concurrency_Lock.json") in rules1

    # 2. Missing Accept: application/json header on Call Tier 3 Worker
    case2 = _copy_n8n(tmp_path / "case2_missing_accept")
    tier3_path = case2 / "Tier3_Redis_Concurrency_Lock.json"
    tier3 = json.loads(tier3_path.read_text(encoding="utf-8"))
    worker = _get_node(tier3, "Call Tier 3 Worker")
    worker["parameters"]["headerParameters"]["parameters"] = [
        h for h in worker["parameters"]["headerParameters"]["parameters"] if h.get("name") != "Accept"
    ]
    tier3_path.write_text(json.dumps(tier3, indent=2), encoding="utf-8")
    rules2 = {(f["rule"], f["source"]) for f in check_n8n_drift.check_n8n_directory(case2)}
    assert ("tier3-worker-missing-accept-json", "Tier3_Redis_Concurrency_Lock.json") in rules2

    # 3. Legacy continueOnFail and missing onError on Redis Acquire Lock (SET NX EX)
    case3 = _copy_n8n(tmp_path / "case3_acquire_legacy")
    tier3_path = case3 / "Tier3_Redis_Concurrency_Lock.json"
    tier3 = json.loads(tier3_path.read_text(encoding="utf-8"))
    acquire = _get_node(tier3, "Redis Acquire Lock (SET NX EX)")
    acquire.pop("onError", None)
    acquire["continueOnFail"] = True
    tier3_path.write_text(json.dumps(tier3, indent=2), encoding="utf-8")
    rules3 = {(f["rule"], f["source"]) for f in check_n8n_drift.check_n8n_directory(case3)}
    assert ("redis-lock-legacy-continue-on-fail", "Tier3_Redis_Concurrency_Lock.json") in rules3
    assert ("redis-lock-missing-on-error", "Tier3_Redis_Concurrency_Lock.json") in rules3

    # 4. Missing onError / retryOnFail / maxTries on Verify Lock Ownership and Redis Release Lock
    for idx, node_name in enumerate(("Verify Lock Ownership", "Redis Release Lock (Atomic Lua CAS)"), start=4):
        case_dir = _copy_n8n(tmp_path / f"case{idx}_redis_retry")
        tier3_path = case_dir / "Tier3_Redis_Concurrency_Lock.json"
        tier3 = json.loads(tier3_path.read_text(encoding="utf-8"))
        rnode = _get_node(tier3, node_name)
        rnode.pop("onError", None)
        rnode.pop("retryOnFail", None)
        rnode["maxTries"] = 1
        tier3_path.write_text(json.dumps(tier3, indent=2), encoding="utf-8")
        findings = check_n8n_drift.check_n8n_directory(case_dir)
        node_rules = {
            f["rule"]
            for f in findings
            if f["source"] == "Tier3_Redis_Concurrency_Lock.json" and node_name in f["message"]
        }
        assert "redis-lock-missing-on-error" in node_rules
        assert "redis-lock-missing-retry" in node_rules

    # 6. Stale /api/jobs/compile target_url in Dynamic_Intake_Compiler.json
    case6 = _copy_n8n(tmp_path / "case6_stale_compile_url")
    comp_path = case6 / "Dynamic_Intake_Compiler.json"
    comp = json.loads(comp_path.read_text(encoding="utf-8"))
    merge_node = _get_node(comp, "Merge Intake JSON")
    merge_node["parameters"]["jsCode"] = merge_node["parameters"]["jsCode"].replace(
        "/api/stage02c/compile", "/api/jobs/compile"
    )
    comp_path.write_text(json.dumps(comp, indent=2), encoding="utf-8")
    rules6 = {(f["rule"], f["source"]) for f in check_n8n_drift.check_n8n_directory(case6)}
    assert ("compiler-invalid-compile-target-url", "Dynamic_Intake_Compiler.json") in rules6


def test_tier3_redis_lock_if_nodes_use_v2_2_schema_and_evaluate_branches() -> None:
    wf = _load_wf("Tier3_Redis_Concurrency_Lock.json")
    if_nodes = [n for n in wf["nodes"] if n.get("type") == "n8n-nodes-base.if"]
    assert {n["name"] for n in if_nodes} == {
        "Valid Target URL?",
        "Lock Acquired?",
        "Within 60s Retry Budget?",
    }

    for node in if_nodes:
        assert node.get("typeVersion") == 2.2, f"{node['name']} must use IF typeVersion 2.2"
        cond_block = node["parameters"]["conditions"]
        assert "string" not in cond_block, f"{node['name']} must not use legacy conditions.string"
        assert "number" not in cond_block, f"{node['name']} must not use legacy conditions.number"
        assert cond_block.get("combinator") == "and"
        assert cond_block.get("options", {}).get("version") == 2
        assert cond_block.get("options", {}).get("typeValidation") == "strict"
        assert isinstance(cond_block.get("conditions"), list) and len(cond_block["conditions"]) >= 1

    if_acquired = _get_node(wf, "Lock Acquired?")
    assert if_acquired["id"] == "if-acquired"
    assert if_acquired["parameters"]["conditions"]["conditions"][0]["operator"] == {
        "type": "string",
        "operation": "equals",
    }

    if_retry = _get_node(wf, "Within 60s Retry Budget?")
    assert if_retry["id"] == "if-retry"
    assert if_retry["parameters"]["conditions"]["conditions"][0]["operator"] == {
        "type": "number",
        "operation": "lt",
    }

    init_js = _get_node(wf, "Init Lock State")["parameters"]["jsCode"]
    [lock_state] = _run_code_node(
        init_js,
        [
            {
                "tenant_id": "tenant-alpha",
                "job_id": "MAT-20261228-001",
                "target_url": "http://host.docker.internal:8726/api/jobs/compile",
                "max_wait_sec": 60,
            }
        ],
    )
    named_nodes = {"Init Lock State": [lock_state]}

    # Lock Acquired?: matching token -> true; mismatched, null, or missing lock_holder -> false
    assert _eval_if_node(if_acquired, {"lock_holder": lock_state["lock_token"]}, named_nodes=named_nodes) is True
    assert _eval_if_node(if_acquired, {"lock_holder": "tenant-alpha:other-job:1"}, named_nodes=named_nodes) is False
    assert _eval_if_node(if_acquired, {"lock_holder": None}, named_nodes=named_nodes) is False
    assert _eval_if_node(if_acquired, {}, named_nodes=named_nodes) is False

    # Within 60s Retry Budget?: future deadline -> true; expired deadline -> false
    assert _eval_if_node(if_retry, {}, named_nodes=named_nodes) is True
    expired_state = {**lock_state, "deadline_ms": lock_state["deadline_ms"] - 120_000}
    assert _eval_if_node(if_retry, {}, named_nodes={"Init Lock State": [expired_state]}) is False

    # Branch connections for both migrated IF nodes remain intact
    connections = wf["connections"]
    assert connections["Lock Acquired?"]["main"][0][0]["node"] == "Call Tier 3 Worker"
    assert connections["Lock Acquired?"]["main"][1][0]["node"] == "Within 60s Retry Budget?"
    assert connections["Within 60s Retry Budget?"]["main"][0][0]["node"] == "Wait 2s Backoff"
    assert connections["Within 60s Retry Budget?"]["main"][1][0]["node"] == "Fail - Lock Timeout"


def test_drift_check_catches_http_resilience_and_root_workflow_regressions(tmp_path: Path) -> None:
    n8n_copy = tmp_path / "n8n"
    n8n_copy.mkdir()
    for src in N8N_DIR.glob("*.json"):
        (n8n_copy / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    # Baseline copy is clean
    assert check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path) == []

    # 1. Missing Accept header on Ollama node + retryOnFail: false on non-Ollama Qdrant HTTP node
    #    + missing errorWorkflow + missing onError on Google Drive node
    wf04_path = n8n_copy / "WF_04_Drive_Catalog.json"
    wf04 = json.loads(wf04_path.read_text(encoding="utf-8"))
    wf04["settings"].pop("errorWorkflow", None)
    embed_node = _get_node(wf04, "Embed (Ollama 768-D)")
    embed_node["parameters"]["sendHeaders"] = False
    embed_node["parameters"]["headerParameters"] = {"parameters": []}
    qdrant_upsert_node = _get_node(wf04, "Upsert Qdrant drive_knowledge_768d")
    qdrant_upsert_node["retryOnFail"] = False
    drive_node = _get_node(wf04, "Drive Search Matter Folder")
    drive_node.pop("onError", None)
    wf04_path.write_text(json.dumps(wf04, indent=2), encoding="utf-8")

    # 2. Invalid retry bounds on a billing workflow
    billing_path = n8n_copy / "WF_Billing_Checkout_Portal.json"
    billing_wf = json.loads(billing_path.read_text(encoding="utf-8"))
    stripe_node = _get_node(billing_wf, "Stripe Create Checkout Session")
    stripe_node["maxTries"] = 1
    stripe_node["waitBetweenTries"] = 500
    billing_path.write_text(json.dumps(billing_wf, indent=2), encoding="utf-8")

    # 3. Legacy continueOnFail: true on HTTP node
    tier3_path = n8n_copy / "Tier3_Redis_Concurrency_Lock.json"
    tier3_wf = json.loads(tier3_path.read_text(encoding="utf-8"))
    worker_node = _get_node(tier3_wf, "Call Tier 3 Worker")
    worker_node["continueOnFail"] = True
    tier3_path.write_text(json.dumps(tier3_wf, indent=2), encoding="utf-8")

    # 4. Missing onError on an HTTP node in Dynamic_Intake_Compiler.json
    compiler_path = n8n_copy / "Dynamic_Intake_Compiler.json"
    compiler_wf = json.loads(compiler_path.read_text(encoding="utf-8"))
    embed_query_node = _get_node(compiler_wf, "Generate 768-D Query Embedding")
    embed_query_node.pop("onError", None)
    compiler_path.write_text(json.dumps(compiler_wf, indent=2), encoding="utf-8")

    # 5. Forbidden root-level workflow JSON export containing live credential ID aU4jDp80s2oqIVR3
    leaked_root = tmp_path / "n8n-flightdeck-colab-url-sync.json"
    leaked_root.write_text(
        json.dumps(
            {
                "name": "Stale Root Export",
                "nodes": [
                    {
                        "name": "Receive Colab URL",
                        "type": "n8n-nodes-base.webhook",
                        "credentials": {"httpHeaderAuth": {"id": "aU4jDp80s2oqIVR3"}},
                    }
                ],
                "connections": {},
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    findings = check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path)
    rules = {f["rule"] for f in findings}
    assert "http-missing-accept-header" in rules
    assert "http-retry-disabled" in rules
    assert "http-invalid-retry-config" in rules
    assert "http-legacy-continue-on-fail" in rules
    assert "http-missing-on-error" in rules
    assert "google-drive-missing-on-error" in rules
    assert "missing-error-workflow" in rules
    assert "root-level-workflow-export" in rules
    assert "leaked-credential-id" in rules
    assert "leaked-credentials-block" in rules


def test_compiler_and_catalog_io_nodes_set_onerror_and_tier2_parser_falls_back_on_error() -> None:
    compiler_wf = _load_wf("Dynamic_Intake_Compiler.json")
    qdrant_node = _get_node(compiler_wf, "Qdrant Domain Rules")
    assert qdrant_node.get("onError") == "continueRegularOutput"
    assert qdrant_node.get("retryOnFail") is True
    assert qdrant_node.get("maxTries") == 3
    assert qdrant_node.get("waitBetweenTries") == 1000
    assert qdrant_node["parameters"]["options"]["timeout"] == 15000

    connections = compiler_wf["connections"]
    for node_name in (
        "Generate 768-D Query Embedding",
        "Ollama Tier 2 Gap Analysis",
    ):
        node = _get_node(compiler_wf, node_name)
        assert node.get("onError") == "continueErrorOutput"
        assert node.get("retryOnFail") is False
        assert node["parameters"]["options"]["timeout"] == 15000
        main_outputs = connections[node_name]["main"]
        assert len(main_outputs) >= 2, f"{node_name} must wire error output index 1"
        error_targets = [edge["node"] for edge in main_outputs[1]]
        assert error_targets == ["Parse Tier 2 Form Fields"]

    # Ensure Generate 768-D Query Embedding error branch does not cascade into Ollama Tier 2 Gap Analysis
    embed_error_targets = [edge["node"] for edge in connections["Generate 768-D Query Embedding"]["main"][1]]
    assert "Ollama Tier 2 Gap Analysis" not in embed_error_targets

    wf04 = _load_wf("WF_04_Drive_Catalog.json")
    drive_node = _get_node(wf04, "Drive Search Matter Folder")
    assert drive_node.get("type") == "n8n-nodes-base.googleDrive"
    assert drive_node.get("onError") == "continueRegularOutput"
    assert drive_node.get("retryOnFail") is True
    assert drive_node.get("maxTries") == 3
    assert drive_node.get("waitBetweenTries") == 1000

    parse_js = _get_node(compiler_wf, "Parse Tier 2 Form Fields")["parameters"]["jsCode"]
    [res] = _run_code_node(
        parse_js,
        [
            {
                "error": {
                    "message": "The service is receiving too many requests from you",
                    "name": "NodeApiError",
                    "httpCode": "503",
                }
            }
        ],
    )
    assert res["fieldCount"] == 3
    fields = json.loads(res["tier2_fields_json"])
    assert fields == [
        {"fieldLabel": "Primary Material & Finish", "fieldType": "text", "requiredField": True},
        {"fieldLabel": "Target Dimensions & Tolerances", "fieldType": "text", "requiredField": True},
        {"fieldLabel": "Delivery Constraints", "fieldType": "textarea", "requiredField": False},
    ]


def test_error_alert_system_defaults_is_external_tenant_true_when_tenant_absent() -> None:
    wf = _load_wf("FlightDeck_Real_Time_Error_Alert_System.json")
    classify_js = _get_node(wf, "Classify Tenant Error Context")["parameters"]["jsCode"]
    [res] = _run_code_node(
        classify_js,
        [
            {
                "workflow": {"id": "OG1VuU1FG25wg9hy", "name": "WF_03_Rev_Invoicer"},
                "execution": {"id": "exec-no-tenant", "lastNodeExecuted": "Compute", "error": {"message": "boom"}},
            }
        ],
    )
    assert res["is_external_tenant"] is True
    assert res["allow_internal_telegram"] is False
    assert res["alertText"] == ""
    assert res["redacted_event"]["internal_telegram_suppressed"] is True


def test_tier3_redis_lock_hardening_ttl_allowlist_header_and_atomic_lua_release() -> None:
    wf = _load_wf("Tier3_Redis_Concurrency_Lock.json")
    init_js = _get_node(wf, "Init Lock State")["parameters"]["jsCode"]
    acquire_node = _get_node(wf, "Redis Acquire Lock (SET NX EX)")
    worker_node = _get_node(wf, "Call Tier 3 Worker")
    release_node = _get_node(wf, "Redis Release Lock (Atomic Lua CAS)")

    # TTL must exceed worker timeout * maxTries (180s * 2 = 360s)
    worker_window_sec = (worker_node["parameters"]["options"]["timeout"] / 1000) * worker_node["maxTries"]
    assert acquire_node["parameters"]["ttl"] > worker_window_sec

    # Call Tier 3 Worker must forward X-Tenant-Id
    headers = {
        h["name"]: h["value"]
        for h in worker_node["parameters"]["headerParameters"]["parameters"]
    }
    assert "X-Tenant-Id" in headers
    assert "tenant_id" in headers["X-Tenant-Id"]

    # Lock release must be a single atomic Redis Lua eval (no separate GET -> IF -> DEL chain)
    assert release_node["type"] == "n8n-nodes-base.redis"
    assert release_node["parameters"]["operation"] == "eval"
    assert "redis.call('get', KEYS[1]) == ARGV[1]" in release_node["parameters"]["script"]
    assert "redis.call('del', KEYS[1])" in release_node["parameters"]["script"]
    assert all(
        n.get("parameters", {}).get("operation") != "delete"
        for n in wf["nodes"]
        if n.get("type") == "n8n-nodes-base.redis"
    )

    # Valid allowlisted target_url passes with lock_ttl > worker_window_sec
    [ok_state] = _run_code_node(
        init_js,
        [
            {
                "tenant_id": "tenant-alpha",
                "job_id": "MAT-20261227-001",
                "target_url": "http://host.docker.internal:8726/api/jobs/compile",
            }
        ],
    )
    assert ok_state["lock_ttl"] > worker_window_sec
    assert ok_state["target_url_valid"] is True
    assert ok_state["target_url"] == "http://host.docker.internal:8726/api/jobs/compile"

    # Disallowed / SSRF target_url values are rejected
    for bad_url in (
        "http://169.254.169.254/latest/meta-data/",
        "https://evil.example.com/steal",
        "file:///etc/passwd",
        "http://user:pass@host.docker.internal:8726/api/jobs/compile",
        "",
    ):
        with pytest.raises(RuntimeError, match="target_url"):
            _run_code_node(
                init_js,
                [
                    {
                        "tenant_id": "tenant-alpha",
                        "job_id": "MAT-20261227-002",
                        "target_url": bad_url,
                    }
                ],
            )


def test_downstream_callbacks_propagate_tenant_id_classification_and_x_tenant_id() -> None:
    # 1. WF_02c & Auto_Draft have no 'internal' fallback and send X-Tenant-Id
    for fname, node_name in (
        ("WF_02c_Verified_Docs.json", "HTTP Request (POST /api/stage02c/compile)"),
        ("FlightDeck_Deterministic_Doc_Auto_Draft.json", "Draft Strict JSON (FlightDeck + Ollama)"),
    ):
        node = _get_node(_load_wf(fname), node_name)
        headers = {h["name"]: h["value"] for h in node["parameters"]["headerParameters"]["parameters"]}
        assert "X-Tenant-Id" in headers
        assert "'internal'" not in headers["X-Tenant-Id"]
        assert '"internal"' not in headers["X-Tenant-Id"]
        assert "'internal'" not in node["parameters"]["jsonBody"]
        assert '"internal"' not in node["parameters"]["jsonBody"]

    # 2. Typst Print Batch propagates tenant_id, classification, and X-Tenant-Id
    pb_wf = _load_wf("SpatialOps_FlightDeck_Typst_Print_Batch.json")
    pb_http = _get_node(pb_wf, "POST Host Print Runner")
    pb_headers = {h["name"]: h["value"] for h in pb_http["parameters"]["headerParameters"]["parameters"]}
    assert "X-Tenant-Id" in pb_headers
    assert "tenant_id" in pb_http["parameters"]["jsonBody"]
    assert "classification" in pb_http["parameters"]["jsonBody"]

    # 3. Intake propagates tenant_id, classification, and X-Tenant-Id
    intake_wf = _load_wf("SpatialOps_FlightDeck_Intake.json")
    intake_http = _get_node(intake_wf, "Create FlightDeck Matter")
    intake_headers = {h["name"]: h["value"] for h in intake_http["parameters"]["headerParameters"]["parameters"]}
    assert "X-Tenant-Id" in intake_headers
    assert "tenant_id" in intake_http["parameters"]["jsonBody"]
    assert "classification" in intake_http["parameters"]["jsonBody"]

    # 4. Assistant propagates tenant_id, classification, and X-Tenant-Id
    asst_wf = _load_wf("SpatialOps_FlightDeck_Assistant.json")
    norm_js = _get_node(asst_wf, "Normalize Intake Payload")["parameters"]["jsCode"]
    [norm_out] = _run_code_node(
        norm_js,
        [{"tenant_id": "tenant-acme", "matter_id": "MAT-20261227-010", "isolation": "CLIENT-ISOLATED"}],
        named_nodes={"FlightDeck Webhook Trigger": [{"body": {"message": "hello"}}]},
    )
    assert norm_out["tenant_id"] == "tenant-acme"
    assert norm_out["classification"] == "CLIENT-ISOLATED"
    for node_name in ("Get_Matter_Status", "Reinject_Inference", "Ollama Fallback Proxy", "Isolated Ollama Proxy"):
        http_node = _get_node(asst_wf, node_name)
        hdrs = {h["name"]: h["value"] for h in http_node["parameters"]["headerParameters"]["parameters"]}
        assert "X-Tenant-Id" in hdrs, f"Missing X-Tenant-Id in Assistant node {node_name}"

    # 5. WF_04_Drive_Catalog includes tenant_id and X-Tenant-Id on Ollama & Qdrant upsert
    wf04 = _load_wf("WF_04_Drive_Catalog.json")
    embed_node = _get_node(wf04, "Embed (Ollama 768-D)")
    embed_hdrs = {h["name"]: h["value"] for h in embed_node["parameters"]["headerParameters"]["parameters"]}
    assert "X-Tenant-Id" in embed_hdrs
    assert "tenant_id" in embed_node["parameters"]["jsonBody"]

    qdrant_node = _get_node(wf04, "Upsert Qdrant drive_knowledge_768d")
    qdrant_hdrs = {h["name"]: h["value"] for h in qdrant_node["parameters"]["headerParameters"]["parameters"]}
    assert "X-Tenant-Id" in qdrant_hdrs
    assert "tenant_id:" in qdrant_node["parameters"]["jsonBody"]
    assert "classification:" in qdrant_node["parameters"]["jsonBody"]


def test_n8n_drift_check_catches_billing_tenant_fallback_regex_and_gate_regressions(tmp_path: Path) -> None:
    n8n_copy = tmp_path / "n8n"
    n8n_copy.mkdir()
    for src in N8N_DIR.glob("*.json"):
        (n8n_copy / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    # Baseline copy passes with 0 findings
    assert check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path) == []

    # 1. Reintroduce 'fieldit-default' and bypass Valid Tenant ID? gate in WF_Billing_Stripe_Webhook.json
    wh_path = n8n_copy / "WF_Billing_Stripe_Webhook.json"
    wh_data = json.loads(wh_path.read_text(encoding="utf-8"))
    for node in wh_data["nodes"]:
        if node.get("name") == "Preserve Dunning Context":
            for assignment in node["parameters"]["assignments"]["assignments"]:
                if assignment.get("name") == "tenant_id":
                    assignment["value"] = (
                        "={{ $('Verify Stripe-Signature & Sign Sync Payload').first()?.json?.tenant_id ?? 'fieldit-default' }}"
                    )
    wh_data["connections"]["Supported Billing Event?"]["main"][0] = [
        {"node": "Sync Entitlement to FlightDeck", "type": "main", "index": 0}
    ]
    wh_data["connections"]["Valid Tenant ID?"]["main"][1] = []
    wh_path.write_text(json.dumps(wh_data, indent=2), encoding="utf-8")

    # 2. Drop TENANT_ID_RE from WF_Billing_Checkout_Portal.json and WF_Billing_Dunning.json
    for fname, node_name in (
        ("WF_Billing_Checkout_Portal.json", "Validate & Build Stripe Session Request"),
        ("WF_Billing_Dunning.json", "Evaluate Dunning Stage & Build Reminder"),
    ):
        p = n8n_copy / fname
        data = json.loads(p.read_text(encoding="utf-8"))
        for node in data["nodes"]:
            if node.get("name") == node_name:
                node["parameters"]["jsCode"] = node["parameters"]["jsCode"].replace(
                    "TENANT_ID_RE", "SKIPPED_RE"
                )
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")

    findings = check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path)
    rules_by_source = {(f["rule"], f["source"]) for f in findings}
    assert ("billing-forbidden-default-tenant-fallback", "WF_Billing_Stripe_Webhook.json") in rules_by_source
    assert ("billing-webhook-missing-tenant-gate", "WF_Billing_Stripe_Webhook.json") in rules_by_source
    assert ("billing-webhook-missing-400-rejection-path", "WF_Billing_Stripe_Webhook.json") in rules_by_source
    assert ("billing-missing-tenant-id-regex", "WF_Billing_Checkout_Portal.json") in rules_by_source
    assert ("billing-missing-tenant-id-regex", "WF_Billing_Dunning.json") in rules_by_source


def test_all_qdrant_http_nodes_standardize_on_host_docker_internal_and_http_header_auth() -> None:
    expected_nodes = (
        (
            "Automated_Pipeline_Checks.json",
            "Check Qdrant 768-D Collection",
            "http://host.docker.internal:6333/collections/drive_knowledge_768d",
        ),
        (
            "Dynamic_Intake_Compiler.json",
            "Qdrant Domain Rules",
            "http://host.docker.internal:6333/collections/drive_knowledge_768d/points/search",
        ),
        (
            "WF_04_Drive_Catalog.json",
            "Upsert Qdrant drive_knowledge_768d",
            "http://host.docker.internal:6333/collections/drive_knowledge_768d/points?wait=true",
        ),
        (
            "SpatialOps_FlightDeck_Assistant.json",
            "Query_Qdrant_Knowledge",
            "http://host.docker.internal:6333/collections/drive_knowledge_768d/points/scroll",
        ),
    )

    for fname, node_name, expected_url in expected_nodes:
        wf = _load_wf(fname)
        node = _get_node(wf, node_name)
        params = node["parameters"]
        assert params["url"] == expected_url
        assert params.get("authentication") == "genericCredentialType"
        assert params.get("genericAuthType") == "httpHeaderAuth"
        assert "credentials" not in node
        assert params.get("sendHeaders") is True
        headers = params.get("headerParameters", {}).get("parameters", [])
        assert any(
            h.get("name") == "Accept" and "application/json" in str(h.get("value"))
            for h in headers
        )
        assert node.get("retryOnFail") is True
        assert node.get("maxTries") in (2, 3)
        assert 1000 <= int(node.get("waitBetweenTries") or 0) <= 2000

    # Pre-flight health report watchdog label must match live host.docker.internal target
    preflight_wf = _load_wf("Automated_Pipeline_Checks.json")
    preflight_js = _get_node(preflight_wf, "Execute Pre-Flight Checks")["parameters"]["jsCode"]
    assert "http://host.docker.internal:6333/collections/drive_knowledge_768d" in preflight_js
    assert "qdrant:6333" not in preflight_js

    # Zero tracked workflows may still reference qdrant:6333
    for wf_path in N8N_DIR.glob("*.json"):
        assert "qdrant:6333" not in wf_path.read_text(encoding="utf-8"), wf_path.name


def test_n8n_drift_check_catches_qdrant_host_and_auth_regressions(tmp_path: Path) -> None:
    n8n_copy = tmp_path / "n8n"
    n8n_copy.mkdir()
    for src in N8N_DIR.glob("*.json"):
        (n8n_copy / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    # Baseline copy passes with 0 findings
    assert check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path) == []

    # 1. Reintroduce forbidden qdrant:6333 hostname in Automated_Pipeline_Checks.json
    preflight_path = n8n_copy / "Automated_Pipeline_Checks.json"
    preflight_data = json.loads(preflight_path.read_text(encoding="utf-8"))
    _get_node(preflight_data, "Check Qdrant 768-D Collection")["parameters"]["url"] = (
        "http://qdrant:6333/collections/drive_knowledge_768d"
    )
    preflight_path.write_text(json.dumps(preflight_data, indent=2), encoding="utf-8")

    # 2. Revert authentication to 'none' in WF_04_Drive_Catalog.json
    wf04_path = n8n_copy / "WF_04_Drive_Catalog.json"
    wf04_data = json.loads(wf04_path.read_text(encoding="utf-8"))
    wf04_qdrant = _get_node(wf04_data, "Upsert Qdrant drive_knowledge_768d")
    wf04_qdrant["parameters"]["authentication"] = "none"
    wf04_path.write_text(json.dumps(wf04_data, indent=2), encoding="utf-8")

    # 3. Drop genericAuthType in Dynamic_Intake_Compiler.json
    compiler_path = n8n_copy / "Dynamic_Intake_Compiler.json"
    compiler_data = json.loads(compiler_path.read_text(encoding="utf-8"))
    compiler_qdrant = _get_node(compiler_data, "Qdrant Domain Rules")
    compiler_qdrant["parameters"].pop("genericAuthType", None)
    compiler_path.write_text(json.dumps(compiler_data, indent=2), encoding="utf-8")

    # 4. Use non-allowlisted Qdrant host in SpatialOps_FlightDeck_Assistant.json
    asst_path = n8n_copy / "SpatialOps_FlightDeck_Assistant.json"
    asst_data = json.loads(asst_path.read_text(encoding="utf-8"))
    _get_node(asst_data, "Query_Qdrant_Knowledge")["parameters"]["url"] = (
        "http://127.0.0.1:6333/collections/drive_knowledge_768d/points/scroll"
    )
    asst_path.write_text(json.dumps(asst_data, indent=2), encoding="utf-8")

    findings = check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path)
    rules_by_source = {(f["rule"], f["source"]) for f in findings}
    assert ("forbidden-http-host-or-route", "Automated_Pipeline_Checks.json") in rules_by_source
    assert ("qdrant-invalid-host", "Automated_Pipeline_Checks.json") in rules_by_source
    assert ("qdrant-missing-http-header-auth", "WF_04_Drive_Catalog.json") in rules_by_source
    assert ("qdrant-missing-http-header-auth", "Dynamic_Intake_Compiler.json") in rules_by_source
    assert ("qdrant-invalid-host", "SpatialOps_FlightDeck_Assistant.json") in rules_by_source


def test_ollama_http_nodes_enforce_15s_wall_time_cap_and_onerror_fallback(tmp_path: Path) -> None:
    expected_ollama_nodes = (
        ("Dynamic_Intake_Compiler.json", "Generate 768-D Query Embedding", "continueErrorOutput"),
        ("Dynamic_Intake_Compiler.json", "Ollama Tier 2 Gap Analysis", "continueErrorOutput"),
        ("FlightDeck_Deterministic_Doc_Auto_Draft.json", "Draft Strict JSON (FlightDeck + Ollama)", "continueErrorOutput"),
        ("SpatialOps_FlightDeck_Assistant.json", "Ollama Fallback Proxy", "continueErrorOutput"),
        ("SpatialOps_FlightDeck_Assistant.json", "Isolated Ollama Proxy", "continueErrorOutput"),
        ("SpatialOps_FlightDeck_Telegram_Router.json", "Check Ollama (Sablier)", "continueRegularOutput"),
        ("WF_04_Drive_Catalog.json", "Embed (Ollama 768-D)", "continueErrorOutput"),
    )

    for fname, node_name, expected_on_error in expected_ollama_nodes:
        wf = _load_wf(fname)
        node = _get_node(wf, node_name)
        timeout = node["parameters"]["options"]["timeout"]
        tries = node["maxTries"] if node.get("retryOnFail") is True else 1
        wait_ms = node.get("waitBetweenTries", 0)
        total_wall_ms = timeout * tries + wait_ms * (tries - 1)
        expected_cap = (
            check_n8n_drift.MAX_STAGE02_TIMEOUT_MS
            if fname == "FlightDeck_Deterministic_Doc_Auto_Draft.json"
            else check_n8n_drift.MAX_OLLAMA_TIMEOUT_MS
        )
        assert node.get("retryOnFail") is False, f"{fname}:{node_name} should use fast-fail retryOnFail: false"
        assert node.get("onError") == expected_on_error
        assert timeout <= expected_cap
        assert total_wall_ms <= expected_cap

    # Copy all 24 workflows into an isolated tmp_path/n8n layout
    n8n_copy = tmp_path / "n8n"
    n8n_copy.mkdir()
    for src in N8N_DIR.glob("*.json"):
        (n8n_copy / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    assert check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path) == []

    # 1. Retry-multiplied wall time > 15000ms on /api/stage02/generate + omitted onError
    autodraft_path = n8n_copy / "FlightDeck_Deterministic_Doc_Auto_Draft.json"
    autodraft_wf = json.loads(autodraft_path.read_text(encoding="utf-8"))
    autodraft_node = _get_node(autodraft_wf, "Draft Strict JSON (FlightDeck + Ollama)")
    autodraft_node["retryOnFail"] = True  # 15000 * 2 + 2000 * 1 = 32000ms
    autodraft_node.pop("onError", None)
    autodraft_path.write_text(json.dumps(autodraft_wf, indent=2), encoding="utf-8")

    # 2. Retry-multiplied wall time > 15000ms on /api/ollama/chat
    asst_path = n8n_copy / "SpatialOps_FlightDeck_Assistant.json"
    asst_wf = json.loads(asst_path.read_text(encoding="utf-8"))
    fallback_node = _get_node(asst_wf, "Ollama Fallback Proxy")
    fallback_node["retryOnFail"] = True  # 12000 * 2 + 1000 * 1 = 25000ms
    # Also verify retryOnFail: true with combined wall time <= 15000ms is allowed (6000 * 2 + 1000 = 13000ms)
    isolated_node = _get_node(asst_wf, "Isolated Ollama Proxy")
    isolated_node["retryOnFail"] = True
    isolated_node["parameters"]["options"]["timeout"] = 6000
    isolated_node["maxTries"] = 2
    isolated_node["waitBetweenTries"] = 1000
    asst_path.write_text(json.dumps(asst_wf, indent=2), encoding="utf-8")

    # 3. Retry-multiplied wall time > 15000ms on :11434
    compiler_path = n8n_copy / "Dynamic_Intake_Compiler.json"
    compiler_wf = json.loads(compiler_path.read_text(encoding="utf-8"))
    gap_node = _get_node(compiler_wf, "Ollama Tier 2 Gap Analysis")
    gap_node["retryOnFail"] = True  # 15000 * 3 + 1000 * 2 = 47000ms
    compiler_path.write_text(json.dumps(compiler_wf, indent=2), encoding="utf-8")

    findings = check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path)
    rules_by_source = {(f["rule"], f["source"]) for f in findings}
    assert ("ollama-timeout-exceeded", "FlightDeck_Deterministic_Doc_Auto_Draft.json") in rules_by_source
    assert ("http-missing-on-error", "FlightDeck_Deterministic_Doc_Auto_Draft.json") in rules_by_source
    assert ("ollama-timeout-exceeded", "SpatialOps_FlightDeck_Assistant.json") in rules_by_source
    assert ("ollama-timeout-exceeded", "Dynamic_Intake_Compiler.json") in rules_by_source

    # Isolated Ollama Proxy (13000ms total wall time) must NOT be flagged
    asst_timeout_msgs = [
        f["message"]
        for f in findings
        if f["rule"] == "ollama-timeout-exceeded" and f["source"] == "SpatialOps_FlightDeck_Assistant.json"
    ]
    assert any("Ollama Fallback Proxy" in msg for msg in asst_timeout_msgs)
    assert all("Isolated Ollama Proxy" not in msg for msg in asst_timeout_msgs)


def _run_code_node_capturing_custom_data(
    js_code: str,
    items: list[dict[str, Any]],
    *,
    mode: str = "runOnceForAllItems",
    named_nodes: dict[str, list[dict[str, Any]]] | None = None,
    execution_id: str = "exec-test-001",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    nodes_map = named_nodes or {}
    if mode == "runOnceForEachItem":
        harness = (
            "const inputItems = JSON.parse(process.argv[1]).map(j => ({ json: j }));\n"
            "const namedNodes = JSON.parse(process.argv[2]);\n"
            "const captured = {};\n"
            "const $execution = { id: process.argv[3], customData: { set: (k, v) => { captured[k] = v; } } };\n"
            "const $ = (name) => {\n"
            "  const arr = (namedNodes[name] || []).map(j => ({ json: j }));\n"
            "  return { all: () => arr, first: () => arr[0], item: arr[0] };\n"
            "};\n"
            "const fn = new Function('$input', '$', '$execution', " + json.dumps(js_code) + ");\n"
            "const out = inputItems.map((it) => fn({ item: it, first: () => it, all: () => [it] }, $, $execution).json);\n"
            "process.stdout.write(JSON.stringify({ out, captured }));\n"
        )
    else:
        harness = (
            "const inputItems = JSON.parse(process.argv[1]).map(j => ({ json: j }));\n"
            "const namedNodes = JSON.parse(process.argv[2]);\n"
            "const $input = { all: () => inputItems, first: () => inputItems[0] };\n"
            "const captured = {};\n"
            "const $execution = { id: process.argv[3], customData: { set: (k, v) => { captured[k] = v; } } };\n"
            "const $ = (name) => {\n"
            "  const arr = (namedNodes[name] || []).map(j => ({ json: j }));\n"
            "  return { all: () => arr, first: () => arr[0], item: arr[0] };\n"
            "};\n"
            "const fn = new Function('$input', '$', '$execution', " + json.dumps(js_code) + ");\n"
            "const out = fn($input, $, $execution).map(x => x.json);\n"
            "process.stdout.write(JSON.stringify({ out, captured }));\n"
        )
    proc = subprocess.run(
        [node_bin, "-e", harness, json.dumps(items), json.dumps(nodes_map), execution_id],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())
    parsed = json.loads(proc.stdout)
    return parsed["out"], parsed["captured"]


def _eval_n8n_expression(expr: str, item: dict[str, Any]) -> Any:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    stripped = expr.strip()
    assert stripped.startswith("={{") and stripped.endswith("}}")
    js_expr = stripped[3:-2].strip()
    harness = (
        "const $json = JSON.parse(process.argv[1]);\n"
        "const fn = new Function('$json', 'return (' + process.argv[2] + ');');\n"
        "const val = fn($json);\n"
        "process.stdout.write(JSON.stringify(val === undefined ? null : val));\n"
    )
    proc = subprocess.run(
        [node_bin, "-e", harness, json.dumps(item), js_expr],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_error_alert_system_handles_realistic_errortrigger_custom_data_and_infra_allowlist() -> None:
    wf = _load_wf("FlightDeck_Real_Time_Error_Alert_System.json")
    classify_js = _get_node(wf, "Classify Tenant Error Context")["parameters"]["jsCode"]
    gate_node = _get_node(wf, "Internal Alert Allowed?")

    # 1. Realistic n8n errorTrigger payload with verified internal execution.customData strings
    internal_custom_payload = {
        "workflow": {"id": "k4gKKV54CGcuktuG", "name": "WF_01_Lock_Gate_Planner"},
        "execution": {
            "id": "exec-20261230-1001",
            "url": "https://n8n.spatialops.llc/workflow/k4gKKV54CGcuktuG/executions/1001",
            "lastNodeExecuted": "HTTP Request (POST /api/stage01)",
            "customData": {
                "tenant_id": "spatialops",
                "isolation": "INTERNAL",
                "is_external_tenant": "false",
            },
            "error": {"message": "Upstream <502> & timeout"},
        },
    }
    [int_res] = _run_code_node(classify_js, [internal_custom_payload])
    assert int_res["allow_internal_telegram"] is True
    assert int_res["is_external_tenant"] is False
    assert int_res["isolation"] == "INTERNAL"
    assert int_res["tenant_id"] == "spatialops"
    assert "Upstream &lt;502&gt; &amp; timeout" in int_res["alertText"]
    assert "Inspect Failure in n8n" in int_res["alertText"]
    assert _eval_if_node(gate_node, int_res) is True

    # 2. String "true" for execution.customData.is_external_tenant suppresses Telegram even with internal tenant_id
    string_external_flag_payload = {
        "workflow": {"id": "k4gKKV54CGcuktuG", "name": "WF_01_Lock_Gate_Planner"},
        "execution": {
            "id": "exec-20261230-1002",
            "lastNodeExecuted": "Guardrail & Boundary Check",
            "customData": {
                "tenant_id": "spatialops",
                "isolation": "INTERNAL",
                "is_external_tenant": "true",
            },
            "error": {"message": "EXTERNAL_FLAG_SECRET_LEAK"},
        },
    }
    [ext_flag_res] = _run_code_node(classify_js, [string_external_flag_payload])
    assert ext_flag_res["allow_internal_telegram"] is False
    assert ext_flag_res["is_external_tenant"] is True
    assert ext_flag_res["isolation"] == "CLIENT-ISOLATED"
    assert ext_flag_res["alertText"] == ""
    assert "EXTERNAL_FLAG_SECRET_LEAK" not in json.dumps(ext_flag_res)
    assert _eval_if_node(gate_node, ext_flag_res) is False

    # 3. External/FieldIT/CLIENT-ISOLATED execution.customData suppresses Telegram with zero PII leakage
    fieldit_custom_payload = {
        "workflow": {"id": "OG1VuU1FG25wg9hy", "name": "WF_03_Rev_Invoicer"},
        "execution": {
            "id": "exec-20261230-1003",
            "lastNodeExecuted": "Invoke WF_Billing_Checkout_Portal",
            "customData": {
                "tenant_id": "tenant-fieldit-99",
                "isolation": "CLIENT-ISOLATED",
                "is_external_tenant": "true",
            },
            "error": {"message": "CLIENT_BILLING_SSN_999-00-1111"},
        },
    }
    [fieldit_res] = _run_code_node(classify_js, [fieldit_custom_payload])
    assert fieldit_res["allow_internal_telegram"] is False
    assert fieldit_res["is_external_tenant"] is True
    assert fieldit_res["isolation"] == "CLIENT-ISOLATED"
    assert fieldit_res["tenant_id"] == "tenant-fieldit-99"
    assert fieldit_res["redacted_event"]["tenant_id"] == "tenant-fieldit-99"
    assert fieldit_res["redacted_event"]["execution_id"] == "exec-20261230-1003"
    assert "CLIENT_BILLING_SSN_999-00-1111" not in json.dumps(fieldit_res)
    assert _eval_if_node(gate_node, fieldit_res) is False

    # 4. Non-allowlisted multi-tenant/billing/email/Telegram/subworkflow callers without customData fail closed
    for wf_id, wf_name in (
        ("OG1VuU1FG25wg9hy", "WF_03_Rev_Invoicer"),
        ("hj2jefXmYFGfx42l", "WF_Billing_Stripe_Webhook"),
        ("A4XvMEl1PBSpCaPZ", "Gmail Important Email Triage"),
        ("DZxpSzSI3BSRl6LW", "SpatialOps: FlightDeck Telegram Router"),
        ("cPxWZBdZHekJDIgL", "Tier3 - Redis Concurrency Lock"),
    ):
        [unverified_res] = _run_code_node(
            classify_js,
            [
                {
                    "workflow": {"id": wf_id, "name": wf_name},
                    "execution": {
                        "id": f"exec-unverified-{wf_id}",
                        "lastNodeExecuted": "Early Entry Node",
                        "error": {"message": "UNVERIFIED_SECRET_TOKEN_42"},
                    },
                }
            ],
        )
        assert unverified_res["allow_internal_telegram"] is False
        assert unverified_res["is_external_tenant"] is True
        assert unverified_res["isolation"] == "CLIENT-ISOLATED"
        assert "UNVERIFIED_SECRET_TOKEN_42" not in json.dumps(unverified_res)
        assert _eval_if_node(gate_node, unverified_res) is False

    # 5. Strictly internal infrastructure allowlist workflows alert on early-node failures without customData
    for infra_id, infra_name in (
        ("uCMJICS5EbQRQt48", "Automated Pipeline Checks (Pre-Flight Gate)"),
        ("WMStuQYXo6NEiHtb", "FlightDeck Colab URL Sync"),
    ):
        [infra_res] = _run_code_node(
            classify_js,
            [
                {
                    "workflow": {"id": infra_id, "name": infra_name},
                    "execution": {
                        "id": f"exec-infra-{infra_id}",
                        "lastNodeExecuted": "Check Qdrant 768-D Collection",
                        "error": {"message": "Connection refused <ECONNREFUSED>"},
                    },
                }
            ],
        )
        assert infra_res["allow_internal_telegram"] is True
        assert infra_res["is_external_tenant"] is False
        assert infra_res["isolation"] == "INTERNAL"
        assert infra_res["tenant_id"] == "spatialops"
        assert "Connection refused &lt;ECONNREFUSED&gt;" in infra_res["alertText"]
        assert _eval_if_node(gate_node, infra_res) is True

        # Even allowlisted infra workflows fail closed if an external/isolated flag is present
        for bad_custom in (
            {"is_external_tenant": "true"},
            {"isolation": "CLIENT-ISOLATED"},
            {"tenant_id": "tenant-fieldit-1"},
        ):
            [blocked_infra] = _run_code_node(
                classify_js,
                [
                    {
                        "workflow": {"id": infra_id, "name": infra_name},
                        "execution": {
                            "id": f"exec-infra-blocked-{infra_id}",
                            "lastNodeExecuted": "Early Node",
                            "customData": bad_custom,
                            "error": {"message": "INFRA_EXTERNAL_SECRET"},
                        },
                    }
                ],
            )
            assert blocked_infra["allow_internal_telegram"] is False
            assert "INFRA_EXTERNAL_SECRET" not in json.dumps(blocked_infra)
            assert _eval_if_node(gate_node, blocked_infra) is False


def test_error_alert_system_redis_audit_sink_namespacing_ttl_and_resilience() -> None:
    wf = _load_wf("FlightDeck_Real_Time_Error_Alert_System.json")
    classify_js = _get_node(wf, "Classify Tenant Error Context")["parameters"]["jsCode"]
    redis_node = _get_node(wf, "Persist Redacted Error Audit (Redis)")

    # Record Redacted Tenant Error Event must connect to the Redis audit sink (no dead-end Set)
    record_targets = [
        edge["node"]
        for branch in wf["connections"]["Record Redacted Tenant Error Event"]["main"]
        for edge in branch
    ]
    assert record_targets == ["Persist Redacted Error Audit (Redis)"]

    # Redis node schema, TTL, bounded retry, continueOnFail, and stripped credentials
    assert redis_node["type"] == "n8n-nodes-base.redis"
    assert "credentials" not in redis_node
    assert redis_node.get("retryOnFail") is True
    assert redis_node.get("maxTries") == 2
    assert redis_node.get("waitBetweenTries") == 1000
    assert redis_node.get("continueOnFail") is True
    params = redis_node["parameters"]
    assert params["operation"] == "set"
    assert params["keyType"] == "string"
    assert params["expire"] is True
    assert params["ttl"] == 604800

    # Evaluate key and value expressions on realistic suppressed payloads
    [ext_res] = _run_code_node(
        classify_js,
        [
            {
                "workflow": {"id": "OG1VuU1FG25wg9hy", "name": "WF_03_Rev_Invoicer"},
                "execution": {
                    "id": "exec-9001",
                    "lastNodeExecuted": "Compute Invoice & Draft Payload",
                    "customData": {
                        "tenant_id": "tenant-fieldit-77",
                        "isolation": "CLIENT-ISOLATED",
                        "is_external_tenant": "true",
                    },
                    "error": {"message": "RAW_SECRET_ERROR_BODY"},
                },
            }
        ],
    )
    redis_key = _eval_n8n_expression(params["key"], ext_res)
    redis_val = _eval_n8n_expression(params["value"], ext_res)
    assert redis_key == "flightdeck:error_audit:tenant-fieldit-77:exec-9001"
    parsed_val = json.loads(redis_val)
    assert parsed_val["tenant_id"] == "tenant-fieldit-77"
    assert parsed_val["execution_id"] == "exec-9001"
    assert parsed_val["raw_payload_redacted"] is True
    assert "RAW_SECRET_ERROR_BODY" not in redis_val

    # Missing customData falls back to unknown-external-tenant and sanitizes unsafe execution_id characters
    [unverified_res] = _run_code_node(
        classify_js,
        [
            {
                "workflow": {"id": "hj2jefXmYFGfx42l", "name": "WF_Billing_Stripe_Webhook"},
                "execution": {
                    "id": "exec:unsafe/id 42",
                    "lastNodeExecuted": "Verify Stripe-Signature & Sign Sync Payload",
                    "error": {"message": "STRIPE_SECRET_PAYLOAD"},
                },
            }
        ],
    )
    sanitized_key = _eval_n8n_expression(params["key"], unverified_res)
    assert sanitized_key == "flightdeck:error_audit:unknown-external-tenant:exec_unsafe_id_42"


def test_calling_workflows_propagate_custom_data_strings_and_guard_runtime_absence() -> None:
    # 1. WF_Common_Isolation_Guard propagates verified internal and external contexts
    guard_wf = _load_wf("WF_Common_Isolation_Guard.json")
    guard_js = _get_node(guard_wf, "Normalize & Enforce Fail-Closed Isolation")["parameters"]["jsCode"]
    _, cap_int = _run_code_node_capturing_custom_data(
        guard_js, [{"tenant_id": "spatialops", "isolation": "INTERNAL"}]
    )
    assert cap_int == {"tenant_id": "spatialops", "isolation": "INTERNAL", "is_external_tenant": "false"}
    _, cap_ext = _run_code_node_capturing_custom_data(
        guard_js, [{"tenant_id": "tenant-fieldit-1", "avenue": "FieldIT", "isolation": "INTERNAL"}]
    )
    assert cap_ext == {
        "tenant_id": "tenant-fieldit-1",
        "isolation": "CLIENT-ISOLATED",
        "is_external_tenant": "true",
    }

    # 2. Group A caller (WF_01_Lock_Gate_Planner Guardrail & Boundary Check)
    wf01 = _load_wf("WF_01_Lock_Gate_Planner.json")
    wf01_js = _get_node(wf01, "Guardrail & Boundary Check")["parameters"]["jsCode"]
    guarded_int = _run_isolation_guard([{"tenant_id": "spatialops", "isolation": "INTERNAL"}])
    _, wf01_cap = _run_code_node_capturing_custom_data(wf01_js, guarded_int)
    assert wf01_cap == {"tenant_id": "spatialops", "isolation": "INTERNAL", "is_external_tenant": "false"}
    # Also executes cleanly without $execution.customData (runtime guard)
    assert _run_code_node(wf01_js, guarded_int)[0]["isolation"] == "INTERNAL"

    # 3. Group A runOnceForEachItem caller (SpatialOps_FlightDeck_Typst_Print_Batch)
    pb_wf = _load_wf("SpatialOps_FlightDeck_Typst_Print_Batch.json")
    pb_js = _get_node(pb_wf, "Encode Payload B")["parameters"]["jsCode"]
    pb_item = _run_isolation_guard(
        [{"tenant_id": "spatialops", "isolation": "INTERNAL", "matter_id": "MAT-20261230-001"}]
    )
    _, pb_cap = _run_code_node_capturing_custom_data(pb_js, pb_item, mode="runOnceForEachItem")
    assert pb_cap == {"tenant_id": "spatialops", "isolation": "INTERNAL", "is_external_tenant": "false"}

    # 4. Group B passthrough node (Set Execution Error Context)
    for fn in (
        "Dynamic_Intake_Compiler.json",
        "FlightDeck_Deterministic_Doc_Auto_Draft.json",
        "Gmail_Important_Email_Triage.json",
        "SpatialOps_FlightDeck_Intake.json",
        "SpatialOps_FlightDeck_Telegram_Router.json",
    ):
        wf_b = _load_wf(fn)
        ctx_js = _get_node(wf_b, "Set Execution Error Context")["parameters"]["jsCode"]
        out_b, cap_b = _run_code_node_capturing_custom_data(ctx_js, guarded_int)
        assert cap_b == {"tenant_id": "spatialops", "isolation": "INTERNAL", "is_external_tenant": "false"}
        assert out_b[0]["tenant_id"] == "spatialops"
        # Runtime existence guard when $execution.customData is absent
        assert _run_code_node(ctx_js, guarded_int)[0]["tenant_id"] == "spatialops"

    # 5. Group C billing caller (WF_Billing_Dunning always marks CLIENT-ISOLATED + is_external_tenant='true')
    dun_wf = _load_wf("WF_Billing_Dunning.json")
    dun_js = _get_node(dun_wf, "Evaluate Dunning Stage & Build Reminder")["parameters"]["jsCode"]
    _, dun_cap = _run_code_node_capturing_custom_data(
        dun_js, [{"tenant_id": "tenant-acme", "attempt_count": 1}]
    )
    assert dun_cap == {
        "tenant_id": "tenant-acme",
        "isolation": "CLIENT-ISOLATED",
        "is_external_tenant": "true",
    }
    assert _run_code_node(dun_js, [{"tenant_id": "tenant-acme", "attempt_count": 1}])[0]["tenant_id"] == "tenant-acme"


def test_n8n_linter_rejects_dead_end_error_sinks_and_missing_caller_custom_data(tmp_path: Path) -> None:
    # 1. Dead-end Set and NoOp nodes in an errorTrigger workflow are rejected
    for sink_type, sink_name in (
        ("n8n-nodes-base.set", "Dead End Set Sink"),
        ("n8n-nodes-base.noOp", "Dead End NoOp Sink"),
    ):
        dead_end_wf = {
            "id": "err-dead-end",
            "name": "Dead End Error Workflow",
            "nodes": [
                {"id": "t1", "name": "Error Trigger", "type": "n8n-nodes-base.errorTrigger", "parameters": {}},
                {"id": "s1", "name": sink_name, "type": sink_type, "parameters": {}},
            ],
            "connections": {
                "Error Trigger": {"main": [[{"node": sink_name, "type": "main", "index": 0}]]}
            },
        }
        findings = lint_n8n_workflows.lint_workflow_data(dead_end_wf, source="dead_end.json")
        assert any(
            f["rule"] == "error-workflow-dead-end-sink" and f["node"] == sink_name
            for f in findings
        )

    # 2. Caller with settings.errorWorkflow outside infra allowlist omitting customData.set is rejected
    missing_ctx_caller = {
        "id": "caller-missing-ctx",
        "name": "Caller Missing Error Context",
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
        "nodes": [
            {
                "id": "c1",
                "name": "Process",
                "type": "n8n-nodes-base.code",
                "typeVersion": 2,
                "parameters": {
                    "mode": "runOnceForAllItems",
                    "jsCode": "return $input.all().map((item, i) => ({ json: item?.json ?? {}, pairedItem: { item: i } }));",
                },
            }
        ],
        "connections": {},
    }
    caller_findings = lint_n8n_workflows.lint_workflow_data(missing_ctx_caller, source="caller.json")
    assert any(f["rule"] == "error-context-missing-custom-data" for f in caller_findings)

    # 3. Allowlisted strictly internal infrastructure workflows pass without customData.set
    for infra_id in ("uCMJICS5EbQRQt48", "WMStuQYXo6NEiHtb"):
        infra_wf = {
            **missing_ctx_caller,
            "id": infra_id,
            "name": f"Infra {infra_id}",
        }
        assert lint_n8n_workflows.lint_workflow_data(infra_wf, source=f"{infra_id}.json") == []

    # 4. All 24 tracked n8n/*.json workflows pass lint_n8n_workflows with 0 issues
    for wf_path in sorted(N8N_DIR.glob("*.json")):
        assert lint_n8n_workflows.lint_file(wf_path) == [], wf_path.name


def _run_telegram_parse_command_node(
    text: str,
    *,
    user_id: int = 7935209535,
    chat_id: int = 7935209535,
    username: str = "operator",
) -> list[dict[str, Any]]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    wf = _load_wf("SpatialOps_FlightDeck_Telegram_Router.json")
    js_code = _get_node(wf, "Parse Command")["parameters"]["jsCode"]
    items = [{"message": {"chat": {"id": chat_id}, "from": {"id": user_id, "username": username}, "text": text}}]
    harness = (
        "const inputItems = JSON.parse(process.argv[1]).map(j => ({ json: j }));\n"
        "const $input = { all: () => inputItems, first: () => inputItems[0], item: inputItems[0] };\n"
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


def _eval_n8n_expression_with_nodes(
    expr: str,
    item: dict[str, Any],
    *,
    named_nodes: dict[str, list[dict[str, Any]]] | None = None,
) -> Any:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    stripped = expr.strip()
    assert stripped.startswith("={{") and stripped.endswith("}}")
    js_expr = stripped[3:-2].strip()
    harness = (
        "const $json = JSON.parse(process.argv[1]);\n"
        "const namedNodes = JSON.parse(process.argv[2]);\n"
        "const $ = (name) => {\n"
        "  const arr = (namedNodes[name] || []).map(j => ({ json: j }));\n"
        "  return { all: () => arr, first: () => arr[0], item: arr[0] };\n"
        "};\n"
        "const fn = new Function('$json', '$', 'return (' + process.argv[3] + ');');\n"
        "const val = fn($json, $);\n"
        "process.stdout.write(JSON.stringify(val === undefined ? null : val));\n"
    )
    proc = subprocess.run(
        [node_bin, "-e", harness, json.dumps(item), json.dumps(named_nodes or {}), js_expr],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_telegram_router_wo_requires_explicit_external_tenant_and_gates_http_wo() -> None:
    wf = _load_wf("SpatialOps_FlightDeck_Telegram_Router.json")
    iso_gate = _get_node(wf, "Isolation Guard Passed?")
    wo_gate = _get_node(wf, "Valid /wo Tenant?")
    http_wo = _get_node(wf, "HTTP /wo")
    reply_invalid = _get_node(wf, "Reply Invalid /wo")
    reply_help = _get_node(wf, "Reply /help")

    # Graph wiring: Command Router /wo -> Valid /wo Tenant? -> HTTP /wo (true) / Reply Invalid /wo (false)
    cmd_wo_targets = [e["node"] for e in wf["connections"]["Command Router"]["main"][1]]
    assert cmd_wo_targets == ["Valid /wo Tenant?"]
    assert [e["node"] for e in wf["connections"]["Valid /wo Tenant?"]["main"][0]] == ["HTTP /wo"]
    assert [e["node"] for e in wf["connections"]["Valid /wo Tenant?"]["main"][1]] == ["Reply Invalid /wo"]
    assert [e["node"] for e in wf["connections"]["Isolation Guard Passed?"]["main"][1]] == ["Reply Invalid /wo"]

    # HTTP /wo jsonBody must contain no 'spatialops' fallback literal
    http_wo_body_expr = str(http_wo["parameters"]["jsonBody"])
    assert "spatialops" not in http_wo_body_expr.lower()

    # Reply /help must document /wo <tenant_id> <details>
    assert "/wo <tenant_id> <details>" in str(reply_help["parameters"]["text"])

    # 1. Valid external tenant passes both gates and forwards tenant_id + work order details
    [parsed_ok] = _run_telegram_parse_command_node("/wo acme-fieldit Replace AP at Site 4")
    [guarded_ok] = _run_isolation_guard([parsed_ok])
    assert guarded_ok["tenant_id"] == "acme-fieldit"
    assert guarded_ok["is_internal_tenant"] is False
    assert guarded_ok["is_external_tenant"] is True
    assert guarded_ok["tenant_vault_collection"] == "tenant_acme-fieldit_768d"
    assert _eval_if_node(iso_gate, guarded_ok) is True
    assert _eval_if_node(wo_gate, guarded_ok) is True
    forwarded_body = json.loads(_eval_n8n_expression(http_wo_body_expr, guarded_ok))
    assert forwarded_body["tenant_id"] == "acme-fieldit"
    assert forwarded_body["args"] == "Replace AP at Site 4"
    assert forwarded_body["avenue"] == "FieldIT"
    assert forwarded_body["isolation"] == "CLIENT-ISOLATED"

    # 2. Missing or malformed tenant_id fails Isolation Guard and Valid /wo Tenant? and emits static usage error
    for bad_cmd in (
        "/wo",
        "/wo ../evil Replace AP at Site 4",
    ):
        [parsed_bad] = _run_telegram_parse_command_node(bad_cmd)
        [guarded_bad] = _run_isolation_guard([parsed_bad])
        assert guarded_bad["is_internal_tenant"] is False
        assert _eval_if_node(iso_gate, guarded_bad) is False
        assert _eval_if_node(wo_gate, guarded_bad) is False
        reject_text = _eval_n8n_expression_with_nodes(
            str(reply_invalid["parameters"]["text"]),
            guarded_bad,
            named_nodes={"Parse Command": [parsed_bad]},
        )
        assert "/wo <tenant_id> <details>" in reject_text
        assert "Replace AP at Site 4" not in reject_text
        assert "../evil" not in reject_text

    # 3. Internal tenant_id is flagged is_internal_tenant=True by guard and rejected by Valid /wo Tenant?
    for internal_cmd in (
        "/wo spatialops Replace AP at Site 4",
        "/wo internal Replace AP at Site 4",
    ):
        [parsed_int] = _run_telegram_parse_command_node(internal_cmd)
        [guarded_int] = _run_isolation_guard([parsed_int])
        assert guarded_int["is_internal_tenant"] is True
        assert guarded_int["is_external_tenant"] is True
        assert _eval_if_node(wo_gate, guarded_int) is False
        reject_text = _eval_n8n_expression_with_nodes(
            str(reply_invalid["parameters"]["text"]),
            guarded_int,
            named_nodes={"Parse Command": [parsed_int]},
        )
        assert "/wo <tenant_id> <details>" in reject_text
        assert "Replace AP at Site 4" not in reject_text


def test_telegram_router_reply_wo_redacts_upstream_payload_and_errors() -> None:
    wf = _load_wf("SpatialOps_FlightDeck_Telegram_Router.json")
    reply_wo = _get_node(wf, "Reply /wo")
    reply_expr = str(reply_wo["parameters"]["text"])

    assert "JSON.stringify($json" not in reply_expr
    assert "$json.error.message" not in reply_expr

    # 1. Success response emits only matter_id, tenant_id, stage, and status
    upstream_ok = {
        "ok": True,
        "matter_id": "MAT-20261230-042",
        "tenant_id": "acme-fieldit",
        "stage": "00b-fieldit-wo",
        "status": "dispatched",
        "client_name": "Top Secret Hospital Network",
        "summary": "Confidential rack wiring and firewall credentials",
        "rawText": "/wo acme-fieldit secret site address 123 Main St",
        "email": "dispatch-admin@secret-client.example",
        "arbitrary_field": "SHOULD_NEVER_LEAK",
    }
    rendered_ok = _eval_n8n_expression_with_nodes(
        reply_expr,
        upstream_ok,
        named_nodes={"Parse Command": [{"chatId": 7935209535, "tenant_id": "acme-fieldit"}]},
    )
    assert "MAT-20261230-042" in rendered_ok
    assert "acme-fieldit" in rendered_ok
    assert "00b-fieldit-wo" in rendered_ok
    assert "dispatched" in rendered_ok
    for forbidden in (
        "Top Secret Hospital Network",
        "Confidential rack wiring",
        "123 Main St",
        "dispatch-admin@secret-client.example",
        "SHOULD_NEVER_LEAK",
    ):
        assert forbidden not in rendered_ok

    # 2. Upstream webhook error returns generic failure status + safe code only
    upstream_err = {
        "error": {
            "httpCode": "502",
            "message": "RAW_UPSTREAM_BODY_LEAK_TOKEN_999",
            "stack": "Error: secret stack trace at /app/internal.js:42",
        }
    }
    rendered_err = _eval_n8n_expression_with_nodes(
        reply_expr,
        upstream_err,
        named_nodes={"Parse Command": [{"chatId": 7935209535, "tenant_id": "acme-fieldit"}]},
    )
    assert "502" in rendered_err
    assert "RAW_UPSTREAM_BODY_LEAK_TOKEN_999" not in rendered_err
    assert "secret stack trace" not in rendered_err

    # 3. Unsafe error code falls back to UPSTREAM_ERROR
    unsafe_err = {"error": {"code": "bad code with spaces / secret", "message": "LEAKED_BODY"}}
    rendered_unsafe = _eval_n8n_expression_with_nodes(
        reply_expr,
        unsafe_err,
        named_nodes={"Parse Command": [{"chatId": 7935209535, "tenant_id": "acme-fieldit"}]},
    )
    assert "UPSTREAM_ERROR" in rendered_unsafe
    assert "LEAKED_BODY" not in rendered_unsafe
    assert "secret" not in rendered_unsafe


def test_n8n_drift_check_catches_telegram_router_wo_tenant_and_redaction_regressions(tmp_path: Path) -> None:
    n8n_copy = tmp_path / "n8n"
    n8n_copy.mkdir()
    for src in N8N_DIR.glob("*.json"):
        (n8n_copy / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    # Baseline passes with 0 findings
    assert check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path) == []

    router_path = n8n_copy / "SpatialOps_FlightDeck_Telegram_Router.json"
    router_data = json.loads(router_path.read_text(encoding="utf-8"))

    # 1. Reintroduce unconditional tenant_id: 'spatialops' in Parse Command
    parse_node = _get_node(router_data, "Parse Command")
    parse_node["parameters"]["jsCode"] = parse_node["parameters"]["jsCode"].replace(
        "tenant_id: tenantId,", "tenant_id: 'spatialops',"
    )

    # 2. Restore 'spatialops' fallback in HTTP /wo
    http_wo = _get_node(router_data, "HTTP /wo")
    http_wo["parameters"]["jsonBody"] = http_wo["parameters"]["jsonBody"].replace(
        "tenant_id: $json.tenant_id,", "tenant_id: $json.tenant_id || 'spatialops',"
    )

    # 3. Restore raw JSON.stringify($json...) in Reply /wo
    reply_wo = _get_node(router_data, "Reply /wo")
    reply_wo["parameters"]["text"] = (
        "={{ $json.error ? '❌ */wo failed:* ' + ($json.error.message || 'Upstream request failed') "
        ": '✅ */wo dispatched:*\\n```json\\n' + JSON.stringify($json, null, 2).slice(0, 1500) + '\\n```' }}"
    )

    # 4. Bypass Valid /wo Tenant? gate by wiring Command Router directly to HTTP /wo
    router_data["connections"]["Command Router"]["main"][1] = [
        {"node": "HTTP /wo", "type": "main", "index": 0}
    ]

    # 5. Drop is_internal_tenant === false from Valid /wo Tenant?
    wo_gate_node = _get_node(router_data, "Valid /wo Tenant?")
    wo_gate_node["parameters"]["conditions"]["conditions"][0]["leftValue"] = (
        "={{ $json.rejected !== true && $json.tenant_valid === true && $json.is_external_tenant === true }}"
    )

    router_path.write_text(json.dumps(router_data, indent=2) + "\n", encoding="utf-8")

    findings = check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path)
    rules_by_source = {(f["rule"], f["source"]) for f in findings}
    assert ("telegram-router-wo-spatialops-default", "SpatialOps_FlightDeck_Telegram_Router.json") in rules_by_source
    assert ("telegram-router-wo-spatialops-fallback", "SpatialOps_FlightDeck_Telegram_Router.json") in rules_by_source
    assert ("telegram-router-wo-raw-json-reply", "SpatialOps_FlightDeck_Telegram_Router.json") in rules_by_source
    assert ("telegram-router-wo-unredacted-reply", "SpatialOps_FlightDeck_Telegram_Router.json") in rules_by_source
    assert ("telegram-router-wo-missing-tenant-gate", "SpatialOps_FlightDeck_Telegram_Router.json") in rules_by_source
    assert ("telegram-router-wo-tenant-guard-drift", "SpatialOps_FlightDeck_Telegram_Router.json") in rules_by_source


def test_telegram_router_all_command_replies_redact_payloads_and_errors() -> None:
    wf = _load_wf("SpatialOps_FlightDeck_Telegram_Router.json")
    command_reply_specs = (
        ("Reply /wo", "00b-fieldit-wo", "dispatched", False),
        ("Reply /intake", "00-intake", "dispatched", False),
        ("Reply /lock", "01-lock-gate", "complete", True),
        ("Reply /quote", "03-quote", "complete", True),
        ("Reply /docs", "02c-docs", "built", True),
        ("Reply /reinject", "09-reinject", "synced", True),
        ("Reply /catalog", "04-catalog", "complete", True),
        ("Reply /audit", "05-audit", "complete", True),
    )

    for node_name, default_stage, default_status, uses_parse_matter_fallback in command_reply_specs:
        node = _get_node(wf, node_name)
        reply_expr = str(node["parameters"]["text"])

        assert "JSON.stringify($json" not in reply_expr, node_name
        assert "$json.error.message" not in reply_expr, node_name

        # 1. Success response emits only allowlisted fields and omits CLIENT-ISOLATED payload fields
        upstream_ok = {
            "ok": True,
            "matter_id": "MAT-20261230-099",
            "tenant_id": "acme-fieldit",
            "stage": default_stage,
            "status": default_status,
            "client_name": "Confidential Client Corp",
            "invoice_total": "$48,500.00",
            "email": "cfo@secret-client.example",
            "intake_summary": "Sensitive discovery notes and credentials",
            "discovery_json": {"wifi_password": "SUPER_SECRET_PASSWORD"},
            "rawText": "secret site notes 742 Evergreen Terrace",
        }
        rendered_ok = _eval_n8n_expression_with_nodes(
            reply_expr,
            upstream_ok,
            named_nodes={
                "Parse Command": [
                    {
                        "chatId": 7935209535,
                        "tenant_id": "acme-fieldit",
                        "matter_id": "MAT-20261230-099",
                    }
                ]
            },
        )
        assert "MAT-20261230-099" in rendered_ok, node_name
        assert "acme-fieldit" in rendered_ok, node_name
        assert default_stage in rendered_ok, node_name
        assert default_status in rendered_ok, node_name
        for forbidden in (
            "Confidential Client Corp",
            "$48,500.00",
            "cfo@secret-client.example",
            "Sensitive discovery notes",
            "SUPER_SECRET_PASSWORD",
            "742 Evergreen Terrace",
        ):
            assert forbidden not in rendered_ok, f"{node_name} leaked {forbidden}"

        # 2. Missing optional fields fall back to Parse Command values or safe literal defaults
        rendered_fallback_from_parse = _eval_n8n_expression_with_nodes(
            reply_expr,
            {"ok": True},
            named_nodes={
                "Parse Command": [
                    {
                        "chatId": 7935209535,
                        "tenant_id": "client-beta",
                        "matter_id": "MAT-20261230-123",
                    }
                ]
            },
        )
        expected_matter_id = "MAT-20261230-123" if uses_parse_matter_fallback else "pending"
        assert f"`matter_id`: `{expected_matter_id}`" in rendered_fallback_from_parse, node_name
        assert "`tenant_id`: `client-beta`" in rendered_fallback_from_parse, node_name
        assert f"`stage`: `{default_stage}`" in rendered_fallback_from_parse, node_name
        assert f"`status`: `{default_status}`" in rendered_fallback_from_parse, node_name

        rendered_literal_defaults = _eval_n8n_expression_with_nodes(
            reply_expr,
            {"ok": True},
            named_nodes={"Parse Command": [{"chatId": 7935209535, "tenant_id": "", "matter_id": ""}]},
        )
        assert "`matter_id`: `pending`" in rendered_literal_defaults, node_name
        assert "`tenant_id`: `unknown`" in rendered_literal_defaults, node_name
        assert f"`stage`: `{default_stage}`" in rendered_literal_defaults, node_name
        assert f"`status`: `{default_status}`" in rendered_literal_defaults, node_name

        # 3. Markdown backticks and newlines are stripped from allowlisted values
        rendered_sanitized = _eval_n8n_expression_with_nodes(
            reply_expr,
            {
                "ok": True,
                "matter_id": "MAT-20261230-001`\nINJECTED",
                "tenant_id": "acme`\r\ntenant",
                "stage": f"{default_stage}`\nnext",
                "status": "ok`\nline2",
            },
            named_nodes={"Parse Command": [{"chatId": 7935209535, "tenant_id": "acme"}]},
        )
        assert "`matter_id`: `MAT-20261230-001INJECTED`" in rendered_sanitized, node_name
        assert "`tenant_id`: `acmetenant`" in rendered_sanitized, node_name
        assert f"`stage`: `{default_stage}next`" in rendered_sanitized, node_name
        assert "`status`: `okline2`" in rendered_sanitized, node_name

        # 4. Upstream error emits regex-validated code only, omitting raw message and stack
        rendered_err = _eval_n8n_expression_with_nodes(
            reply_expr,
            {
                "error": {
                    "httpCode": "502",
                    "message": "RAW_UPSTREAM_BODY_LEAK_TOKEN_999",
                    "stack": "Error: internal stack trace",
                }
            },
            named_nodes={"Parse Command": [{"chatId": 7935209535, "tenant_id": "acme-fieldit"}]},
        )
        assert "`status`: `error`" in rendered_err, node_name
        assert "`code`: `502`" in rendered_err, node_name
        assert "RAW_UPSTREAM_BODY_LEAK_TOKEN_999" not in rendered_err, node_name
        assert "internal stack trace" not in rendered_err, node_name

        # 5. Missing, whitespace, or special-character error codes fall back to UPSTREAM_ERROR
        for bad_error in (
            {"error": {"message": "SECRET_WITHOUT_CODE"}},
            {"error": {"code": "   ", "message": "SECRET_WHITESPACE_CODE"}},
            {"error": {"code": "bad code / secret", "message": "SECRET_SPECIAL_CODE"}},
        ):
            rendered_bad = _eval_n8n_expression_with_nodes(
                reply_expr,
                bad_error,
                named_nodes={"Parse Command": [{"chatId": 7935209535, "tenant_id": "acme-fieldit"}]},
            )
            assert "`code`: `UPSTREAM_ERROR`" in rendered_bad, node_name
            assert "SECRET_" not in rendered_bad, node_name
            assert "bad code" not in rendered_bad, node_name


def test_telegram_router_reply_status_redacts_errors_and_preserves_models() -> None:
    wf = _load_wf("SpatialOps_FlightDeck_Telegram_Router.json")
    reply_status = _get_node(wf, "Reply /status")
    reply_expr = str(reply_status["parameters"]["text"])

    assert "JSON.stringify($json" not in reply_expr
    assert "$json.error.message" not in reply_expr

    # 1. Online response preserves allowlisted models list and omits extra fields
    rendered_online = _eval_n8n_expression_with_nodes(
        reply_expr,
        {
            "models": [{"name": "qwen2.5:7b"}, {"name": "nomic-embed-text"}],
            "internal_secret": "SHOULD_NOT_APPEAR",
        },
        named_nodes={"Parse Command": [{"chatId": 7935209535}]},
    )
    assert "ONLINE" in rendered_online
    assert "`qwen2.5:7b`" in rendered_online
    assert "`nomic-embed-text`" in rendered_online
    assert "SHOULD_NOT_APPEAR" not in rendered_online

    # 2. Offline error emits validated code only and omits raw $json.error.message
    rendered_offline = _eval_n8n_expression_with_nodes(
        reply_expr,
        {"error": {"httpCode": "503", "message": "RAW_OLLAMA_INTERNAL_ERROR_LEAK"}},
        named_nodes={"Parse Command": [{"chatId": 7935209535}]},
    )
    assert "OFFLINE" in rendered_offline
    assert "`code`: `503`" in rendered_offline
    assert "RAW_OLLAMA_INTERNAL_ERROR_LEAK" not in rendered_offline

    # 3. Invalid error code falls back to UPSTREAM_ERROR
    rendered_invalid = _eval_n8n_expression_with_nodes(
        reply_expr,
        {"error": {"code": "invalid code / details", "message": "RAW_LEAK"}},
        named_nodes={"Parse Command": [{"chatId": 7935209535}]},
    )
    assert "`code`: `UPSTREAM_ERROR`" in rendered_invalid
    assert "RAW_LEAK" not in rendered_invalid
    assert "invalid code" not in rendered_invalid


def test_n8n_drift_check_catches_all_telegram_router_reply_redaction_regressions(
    tmp_path: Path,
) -> None:
    def _make_n8n_copy(subdir: str) -> tuple[Path, Path]:
        n8n_copy = tmp_path / subdir / "n8n"
        n8n_copy.mkdir(parents=True)
        for src in N8N_DIR.glob("*.json"):
            (n8n_copy / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
        return n8n_copy, n8n_copy / "SpatialOps_FlightDeck_Telegram_Router.json"

    other_command_replies = (
        "Reply /intake",
        "Reply /lock",
        "Reply /quote",
        "Reply /docs",
        "Reply /reinject",
        "Reply /catalog",
        "Reply /audit",
    )

    # 1. Reintroducing JSON.stringify($json and $json.error.message on any command reply node is flagged
    n8n_raw, router_raw_path = _make_n8n_copy("raw_json")
    router_raw = json.loads(router_raw_path.read_text(encoding="utf-8"))
    for node_name in other_command_replies:
        node = _get_node(router_raw, node_name)
        node["parameters"]["text"] = (
            "={{ $json.error ? '❌ failed: ' + ($json.error.message || 'err') "
            ": JSON.stringify($json, null, 2).slice(0, 1500) }}"
        )
    reply_status = _get_node(router_raw, "Reply /status")
    reply_status["parameters"]["text"] = (
        "={{ $json.error ? '❌ OFFLINE ' + ($json.error.message || 'Unreachable') : 'ONLINE' }}"
    )
    reply_fallback = _get_node(router_raw, "Reply Fallback")
    reply_fallback["parameters"]["text"] = "={{ JSON.stringify($json) }}"
    router_raw_path.write_text(json.dumps(router_raw, indent=2) + "\n", encoding="utf-8")

    findings_raw = check_n8n_drift.check_n8n_directory(n8n_raw, repo_root=n8n_raw.parent)
    raw_json_messages = [
        f["message"] for f in findings_raw if f["rule"] == "telegram-router-raw-json-reply"
    ]
    unredacted_messages = [
        f["message"] for f in findings_raw if f["rule"] == "telegram-router-unredacted-reply"
    ]
    for node_name in other_command_replies:
        assert any(node_name in msg for msg in raw_json_messages), f"missing raw-json finding for {node_name}"
        assert any(node_name in msg for msg in unredacted_messages), f"missing unredacted finding for {node_name}"
    assert any("Reply /status" in msg for msg in unredacted_messages)
    assert any("Reply Fallback" in msg for msg in raw_json_messages)

    # 2. Dropping an allowlisted field or error-code redaction without JSON.stringify is still caught
    n8n_allowlist, router_allowlist_path = _make_n8n_copy("dropped_allowlist")
    router_allowlist = json.loads(router_allowlist_path.read_text(encoding="utf-8"))
    for node_name in other_command_replies:
        node = _get_node(router_allowlist, node_name)
        node["parameters"]["text"] = str(node["parameters"]["text"]).replace("tenant_id", "omitted_field")
    reply_status_allowlist = _get_node(router_allowlist, "Reply /status")
    reply_status_allowlist["parameters"]["text"] = str(
        reply_status_allowlist["parameters"]["text"]
    ).replace("UPSTREAM_ERROR", "GENERIC")
    router_allowlist_path.write_text(json.dumps(router_allowlist, indent=2) + "\n", encoding="utf-8")

    findings_allowlist = check_n8n_drift.check_n8n_directory(
        n8n_allowlist, repo_root=n8n_allowlist.parent
    )
    allowlist_messages = [
        f["message"] for f in findings_allowlist if f["rule"] == "telegram-router-unredacted-reply"
    ]
    for node_name in (*other_command_replies, "Reply /status"):
        assert any(node_name in msg for msg in allowlist_messages), f"missing allowlist finding for {node_name}"


def test_n8n_drift_check_enforces_static_webhook_to_smoke_test_parity(tmp_path: Path) -> None:
    # 1. Current repository passes with 0 findings (15/15 active webhooks covered)
    assert check_n8n_drift.check_n8n_directory(N8N_DIR, repo_root=REPO_ROOT) == []

    # 2. Removing a tracked webhook path from SMOKE_TEST_WEBHOOK_PATHS fails static parity
    n8n_copy = tmp_path / "n8n"
    scripts_copy = tmp_path / "scripts"
    n8n_copy.mkdir()
    scripts_copy.mkdir()
    for src in N8N_DIR.glob("*.json"):
        (n8n_copy / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")

    smoke_src = (REPO_ROOT / "scripts" / "n8n_webhook_smoke_test.py").read_text(encoding="utf-8")
    smoke_copy = scripts_copy / "n8n_webhook_smoke_test.py"
    smoke_copy.write_text(smoke_src, encoding="utf-8")
    assert check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path) == []

    smoke_missing = smoke_src.replace('    "/webhook/flightdeck-colab-url-get",\n', "")
    assert smoke_missing != smoke_src
    smoke_copy.write_text(smoke_missing, encoding="utf-8")

    findings_missing = check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path)
    coverage_findings = [
        f for f in findings_missing if f["rule"] == "webhook-missing-smoke-coverage"
    ]
    assert len(coverage_findings) == 1
    assert coverage_findings[0]["source"] == "FlightDeck_Colab_URL_Sync.json"
    assert "/webhook/flightdeck-colab-url-get" in coverage_findings[0]["message"]

    # 3. Adding a new uncovered webhook node in n8n/*.json also fails static parity
    smoke_copy.write_text(smoke_src, encoding="utf-8")
    colab_path = n8n_copy / "FlightDeck_Colab_URL_Sync.json"
    colab_data = json.loads(colab_path.read_text(encoding="utf-8"))
    colab_data["nodes"].append(
        {
            "id": "uncovered-webhook-node",
            "name": "Uncovered Probe Webhook",
            "type": "n8n-nodes-base.webhook",
            "typeVersion": 2.1,
            "position": [240, 760],
            "parameters": {
                "path": "uncovered-new-endpoint",
                "httpMethod": "POST",
                "authentication": "headerAuth",
            },
        }
    )
    colab_path.write_text(json.dumps(colab_data, indent=2) + "\n", encoding="utf-8")

    findings_added = check_n8n_drift.check_n8n_directory(n8n_copy, repo_root=tmp_path)
    added_coverage = [
        f for f in findings_added if f["rule"] == "webhook-missing-smoke-coverage"
    ]
    assert len(added_coverage) == 1
    assert "/webhook/uncovered-new-endpoint" in added_coverage[0]["message"]


def test_check_live_n8n_parity_detects_legacy_webhook_url_domain(tmp_path: Path) -> None:
    wf = {
        "id": "WMStuQYXo6NEiHtb",
        "name": "FlightDeck Colab URL Sync",
        "nodes": [
            {
                "name": "Receive Colab URL",
                "type": "n8n-nodes-base.webhook",
                "parameters": {"path": "flightdeck-colab-url", "httpMethod": "POST"},
            }
        ],
        "connections": {},
        "settings": {"errorWorkflow": "51wm6aCPgbnUSRSC"},
    }
    (tmp_path / "FlightDeck_Colab_URL_Sync.json").write_text(
        json.dumps(wf, indent=2) + "\n",
        encoding="utf-8",
    )

    # 1. Live workflow metadata advertising legacy n8n.defiantfungi.com fails with actionable guidance
    live_wf_legacy = {
        **wf,
        "meta": {
            "triggerInfo": [
                {
                    "webhookUrl": "https://n8n.defiantfungi.com/webhook/flightdeck-colab-url",
                }
            ]
        },
    }
    findings_legacy_meta = check_n8n_drift.check_live_n8n_parity(
        tmp_path,
        base_url="https://n8n.spatialops.llc",
        api_key="test-api-key",
        request_fn=lambda *a, **kw: {"data": [live_wf_legacy], "nextCursor": None},
    )
    legacy_findings = [
        f for f in findings_legacy_meta if f["rule"] == "live-webhook-legacy-domain"
    ]
    assert len(legacy_findings) == 1
    assert "WMStuQYXo6NEiHtb" in legacy_findings[0]["source"]
    assert "n8n.defiantfungi.com" in legacy_findings[0]["message"]
    assert "https://n8n.spatialops.llc" in legacy_findings[0]["message"]
    assert "docs/N8N_TUNNEL_ACCESS_RUNBOOK.md" in legacy_findings[0]["message"]

    # 2. Legacy base_url itself also fails with live-webhook-legacy-domain
    findings_legacy_base = check_n8n_drift.check_live_n8n_parity(
        tmp_path,
        base_url="https://n8n.defiantfungi.com",
        api_key="test-api-key",
        request_fn=lambda *a, **kw: {"data": [wf], "nextCursor": None},
    )
    assert any(f["rule"] == "live-webhook-legacy-domain" for f in findings_legacy_base)

    # 3. Canonical https://n8n.spatialops.llc metadata passes with 0 findings
    live_wf_canonical = {
        **wf,
        "meta": {
            "triggerInfo": [
                {
                    "webhookUrl": "https://n8n.spatialops.llc/webhook/flightdeck-colab-url",
                }
            ]
        },
    }
    findings_ok = check_n8n_drift.check_live_n8n_parity(
        tmp_path,
        base_url="https://n8n.spatialops.llc",
        api_key="test-api-key",
        request_fn=lambda *a, **kw: {"data": [live_wf_canonical], "nextCursor": None},
    )
    assert findings_ok == []
