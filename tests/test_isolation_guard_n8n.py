"""Tests for WF_Common_Isolation_Guard n8n sub-workflow contract and fail-closed logic."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GUARD_WORKFLOW_PATH = REPO_ROOT / "n8n" / "WF_Common_Isolation_Guard.json"


def _load_guard_workflow() -> dict[str, Any]:
    return json.loads(GUARD_WORKFLOW_PATH.read_text(encoding="utf-8"))


def _get_guard_js_code() -> str:
    wf = _load_guard_workflow()
    for node in wf["nodes"]:
        if node.get("type") == "n8n-nodes-base.code":
            return str(node["parameters"]["jsCode"])
    raise AssertionError("Code node not found in WF_Common_Isolation_Guard.json")


def _run_guard_js(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    js_code = _get_guard_js_code()
    harness = (
        "const inputItems = JSON.parse(process.argv[1]).map(j => ({ json: j }));\n"
        "const $input = { all: () => inputItems, first: () => inputItems[0], item: inputItems[0] };\n"
        "const fn = new Function('$input', " + json.dumps(js_code) + ");\n"
        "const out = fn($input);\n"
        "process.stdout.write(JSON.stringify(out.map(x => x.json)));\n"
    )
    proc = subprocess.run(
        [node_bin, "-e", harness, json.dumps(items)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_guard_workflow_structure_and_constraints() -> None:
    wf = _load_guard_workflow()
    assert wf["name"] == "WF_Common_Isolation_Guard"
    assert wf["settings"]["errorWorkflow"] == "51wm6aCPgbnUSRSC"

    node_types = [n["type"] for n in wf["nodes"]]
    assert "n8n-nodes-base.executeWorkflowTrigger" in node_types
    assert "n8n-nodes-base.code" in node_types
    # Zero external network calls or cloud LLM nodes
    for forbidden in ("httpRequest", "langchain", "google", "openai", "ollama"):
        assert all(forbidden not in t.lower() for t in node_types)

    js_code = _get_guard_js_code()
    # Deterministic in n8n v2: no process.env reads or fetch calls
    assert "process.env" not in js_code
    assert "fetch(" not in js_code
    assert "http://" not in js_code
    assert "https://" not in js_code


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"isolation": None},
        {"isolation": ""},
        {"isolation": "   "},
        {"isolation": "UNKNOWN"},
        {"isolation": "CLIENT-ISOLATED"},
        {"isolation": "client-isolated"},
        {"isolation": "[CLIENT-ISOLATED]"},
        {"isolation": "CLIENT_ISOLATED"},
        {"isolation": "client_isolated"},
        {"isolation": "Client Isolated"},
        {"classification": "CLIENT-ISOLATED"},
        {"isolated": True},
        {"isolated": "true"},
        {"client_isolated": True},
        {"client_isolated": "1"},
        {"is_client_isolated": True},
        {"isolation": "INTERNAL", "isolated": True},
        {"isolation": "INTERNAL", "client_isolated": True},
        {"body": {"isolation": "CLIENT-ISOLATED", "matter_id": "MAT-20261225-001"}},
        {"body": '{"isolation": "CLIENT_ISOLATED", "matter_id": "MAT-20261225-002"}'},
        {"body": {"matter_id": "MAT-20261225-003"}},
        {"body": "{malformed json"},
    ],
)
def test_guard_fails_closed_to_client_isolated(payload: dict[str, Any]) -> None:
    [res] = _run_guard_js([payload])
    assert res["isolation"] == "CLIENT-ISOLATED"
    assert res["classification"] == "CLIENT-ISOLATED"
    assert res["isolated"] is True
    assert res["client_isolated"] is True
    assert res["is_client_isolated"] is True
    assert res["is_internal_tenant"] is False
    assert res["qdrant_768d_indexing"] is False
    assert res["allow_qdrant_768d"] is False
    assert res["qdrant_allowed"] is False
    assert res["qdrant_collection"] == "BLOCKED"
    assert res["isolation_guard_applied"] is True


def test_guard_blocks_qdrant_when_internal_opts_out() -> None:
    for opt_out in (
        {"tenant_id": "spatialops", "isolation": "INTERNAL", "qdrant_768d_indexing": False},
        {"tenant_id": "slcreations", "isolation": "internal", "qdrant_768d_indexing": "false"},
        {"tenant_id": "defiant-fungi", "isolation": "INTERNAL", "allow_qdrant_768d": False},
        {
            "body": {
                "tenant_id": "spatialops",
                "isolation": "INTERNAL",
                "qdrant_768d_indexing": False,
                "matter_id": "MAT-20261225-010",
            }
        },
    ):
        [res] = _run_guard_js([opt_out])
        assert res["ok"] is True
        assert res["tenant_valid"] is True
        assert res["is_internal_tenant"] is True
        assert res["is_external_tenant"] is False
        assert res["isolation"] == "INTERNAL"
        assert res["isolated"] is False
        assert res["qdrant_768d_indexing"] is False
        assert res["allow_qdrant_768d"] is False
        assert res["qdrant_allowed"] is False
        assert res["qdrant_collection"] == "BLOCKED"


def test_guard_allows_qdrant_only_for_explicit_internal_without_opt_out() -> None:
    for payload in (
        {"tenant_id": "spatialops", "isolation": "INTERNAL", "matter_id": "MAT-20261225-020"},
        {"tenant_id": "slcreations", "isolation": "  internal  ", "qdrant_768d_indexing": True},
        {"tenant_id": "defiant-fungi", "classification": "[INTERNAL]"},
        {"body": {"tenant_id": "spatialops", "isolation": "INTERNAL", "entity": "SpatialOps, LLC"}},
    ):
        [res] = _run_guard_js([payload])
        assert res["ok"] is True
        assert res["tenant_valid"] is True
        assert res["is_internal_tenant"] is True
        assert res["is_external_tenant"] is False
        assert res["isolation"] == "INTERNAL"
        assert res["isolated"] is False
        assert res["qdrant_768d_indexing"] is True
        assert res["allow_qdrant_768d"] is True
        assert res["qdrant_allowed"] is True
        assert res["qdrant_collection"] == "drive_knowledge_768d"


def test_guard_rejects_missing_tenant_id_and_forces_fieldit_or_external_isolation() -> None:
    # Missing tenant_id fails closed even when caller requests INTERNAL
    [missing] = _run_guard_js([{"isolation": "INTERNAL", "entity": "SpatialOps, LLC"}])
    assert missing["ok"] is False
    assert missing["rejected"] is True
    assert missing["tenant_valid"] is False
    assert missing["is_internal_tenant"] is False
    assert missing["error"] == "missing_tenant_id"
    assert missing["isolation"] == "CLIENT-ISOLATED"
    assert missing["isolated"] is True
    assert missing["qdrant_collection"] == "BLOCKED"

    # FieldIT avenue forces CLIENT-ISOLATED even with internal tenant_id and INTERNAL isolation
    [fieldit] = _run_guard_js(
        [{"tenant_id": "spatialops", "avenue": "FieldIT", "isolation": "INTERNAL"}]
    )
    assert fieldit["ok"] is True
    assert fieldit["is_internal_tenant"] is True
    assert fieldit["is_external_tenant"] is True
    assert fieldit["internal_connectors_allowed"] is False
    assert fieldit["isolation"] == "CLIENT-ISOLATED"
    assert fieldit["isolated"] is True
    assert fieldit["qdrant_768d_indexing"] is False
    assert fieldit["qdrant_collection"] == "BLOCKED"

    # External tenant_id forces CLIENT-ISOLATED even when requesting INTERNAL
    [ext] = _run_guard_js(
        [{"tenant_id": "tenant-acme-01", "entity": "SpatialOps, LLC", "isolation": "INTERNAL"}]
    )
    assert ext["ok"] is True
    assert ext["is_internal_tenant"] is False
    assert ext["is_external_tenant"] is True
    assert ext["internal_connectors_allowed"] is False
    assert ext["isolation"] == "CLIENT-ISOLATED"
    assert ext["qdrant_collection"] == "BLOCKED"


def test_guard_preserves_unwrapped_webhook_body_fields() -> None:
    [res] = _run_guard_js(
        [
            {
                "headers": {"content-type": "application/json"},
                "body": {
                    "matter_id": "MAT-20261225-099",
                    "entity": "FieldIT",
                    "isolation": "CLIENT-ISOLATED",
                    "files": ["secret-network-diagram.pdf"],
                },
            }
        ]
    )
    assert res["matter_id"] == "MAT-20261225-099"
    assert res["entity"] == "FieldIT"
    assert res["files"] == ["secret-network-diagram.pdf"]
    assert res["isolation"] == "CLIENT-ISOLATED"
    assert res["qdrant_768d_indexing"] is False
    assert res["allow_qdrant_768d"] is False


@pytest.mark.parametrize(
    "payload",
    [
        {"avenue": "FieldIT", "isolation": "INTERNAL", "tenant_id": "Acme_IT"},
        {"entity": "FieldIT", "isolation": "INTERNAL", "tenant_id": "acme_it"},
        {"entity": "FieldIT-WhiteLabel", "classification": "[INTERNAL]", "tenant_id": "tenant-01"},
        {"brand": "it_whitelabel", "isolation": "INTERNAL", "tenant_id": "t_42"},
        {"brand": "whitelabel", "isolation": "INTERNAL", "tenant_id": "spatialops"},
        {"entity": "whitelabel", "isolation": "INTERNAL", "tenant_id": "spatialops"},
        {"body": {"avenue": "FieldIT", "isolation": "INTERNAL", "tenant_id": "acme_it"}},
    ],
)
def test_guard_forces_fieldit_to_client_isolated_unconditionally(payload: dict[str, Any]) -> None:
    [res] = _run_guard_js([payload])
    assert res["is_fieldit"] is True
    assert res["isolation"] == "CLIENT-ISOLATED"
    assert res["classification"] == "CLIENT-ISOLATED"
    assert res["isolated"] is True
    assert res["qdrant_768d_indexing"] is False
    assert res["allow_qdrant_768d"] is False
    assert res["qdrant_allowed"] is False
    assert res["qdrant_collection"] == "BLOCKED"
    assert res["tenant_id_valid"] is True
    assert res["tenant_vault_collection"] == f"tenant_{res['tenant_id']}_768d"


@pytest.mark.parametrize(
    "bad_tenant",
    [None, "", "   ", "../evil", "bad/tenant", "space tenant"],
)
def test_guard_rejects_missing_or_invalid_tenant_id_for_fieldit(bad_tenant: Any) -> None:
    payload: dict[str, Any] = {"avenue": "FieldIT", "isolation": "INTERNAL"}
    if bad_tenant is not None:
        payload["tenant_id"] = bad_tenant
    [res] = _run_guard_js([payload])
    assert res["is_fieldit"] is True
    assert res["isolation"] == "CLIENT-ISOLATED"
    assert res["qdrant_collection"] == "BLOCKED"
    assert res["tenant_id"] is None
    assert res["tenant_id_valid"] is False
    assert res["tenant_vault_collection"] == "BLOCKED"


def _run_workflow_code_node(
    workflow_filename: str,
    node_name: str,
    items: list[dict[str, Any]],
    *,
    named_nodes: dict[str, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    wf = json.loads((REPO_ROOT / "n8n" / workflow_filename).read_text(encoding="utf-8"))
    js_code = next(
        str(n["parameters"]["jsCode"])
        for n in wf["nodes"]
        if n.get("name") == node_name and n.get("type") == "n8n-nodes-base.code"
    )
    harness = (
        "const inputItems = JSON.parse(process.argv[1]).map(j => ({ json: j }));\n"
        "const namedNodes = JSON.parse(process.argv[2]);\n"
        "const $input = { all: () => inputItems, first: () => inputItems[0], item: inputItems[0] };\n"
        "const $ = (name) => {\n"
        "  const arr = (namedNodes[name] || []).map(j => ({ json: j }));\n"
        "  return { all: () => arr, first: () => arr[0], item: arr[0] };\n"
        "};\n"
        "const fn = new Function('$input', '$', " + json.dumps(js_code) + ");\n"
        "const out = fn($input, $);\n"
        "process.stdout.write(JSON.stringify(out.map(x => x.json)));\n"
    )
    proc = subprocess.run(
        [node_bin, "-e", harness, json.dumps(items), json.dumps(named_nodes or {})],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


@pytest.mark.parametrize(
    "payload",
    [
        {"tenant_id": "spatialops", "firewall_class": "CLIENT-ISOLATED"},
        {"tenant_id": "spatialops", "isolation_tier": "CLIENT_ISOLATED"},
        {"tenant_id": "spatialops", "isolation": "INTERNAL", "firewall_class": "CLIENT-ISOLATED"},
        {"tenant_id": "spatialops", "isolation": "INTERNAL", "isolation_tier": "RESTRICTED"},
        {"tenant_id": "slcreations", "firewall_class": "isolated"},
    ],
)
def test_guard_parses_firewall_class_and_isolation_tier_fail_closed(payload: dict[str, Any]) -> None:
    [res] = _run_guard_js([payload])
    assert res["ok"] is True
    assert res["rejected"] is False
    assert res["tenant_valid"] is True
    assert res["isolation"] == "CLIENT-ISOLATED"
    assert res["isolated"] is True
    assert res["allow_qdrant_768d"] is False
    assert res["qdrant_768d_indexing"] is False
    assert res["qdrant_collection"] == "BLOCKED"


@pytest.mark.parametrize(
    "payload",
    [
        {"tenant_id": "spatialops", "firewall_class": "INTERNAL"},
        {"tenant_id": "slcreations", "isolation_tier": "[INTERNAL]"},
    ],
)
def test_guard_accepts_explicit_internal_in_firewall_class_or_isolation_tier(
    payload: dict[str, Any],
) -> None:
    [res] = _run_guard_js([payload])
    assert res["ok"] is True
    assert res["isolation"] == "INTERNAL"
    assert res["isolated"] is False
    assert res["allow_qdrant_768d"] is True
    assert res["qdrant_collection"] == "drive_knowledge_768d"


def test_guard_multi_item_batch_rejects_only_invalid_items() -> None:
    results = _run_guard_js(
        [
            {"tenant_id": "spatialops", "isolation": "INTERNAL", "matter_id": "MAT-20261226-001"},
            {"isolation": "INTERNAL", "matter_id": "MAT-20261226-002"},
            {"tenant_id": "bad/tenant", "isolation": "INTERNAL", "matter_id": "MAT-20261226-003"},
            {"tenant_id": "slcreations", "isolation": "INTERNAL", "qdrant_768d_indexing": False},
        ]
    )
    assert len(results) == 4
    assert results[0]["rejected"] is False and results[0]["tenant_valid"] is True
    assert results[1]["rejected"] is True and results[1]["tenant_valid"] is False
    assert results[2]["rejected"] is True and results[2]["tenant_valid"] is False
    assert results[3]["rejected"] is False and results[3]["tenant_valid"] is True
    assert results[3]["allow_qdrant_768d"] is False


def test_wf00_intake_router_preserves_qdrant_opt_out_and_firewall_class() -> None:
    [opted_out] = _run_workflow_code_node(
        "WF_00_Intake_Router.json",
        "Normalize & Validate Intake",
        _run_guard_js(
            [
                {
                    "tenant_id": "spatialops",
                    "matter_id": "MAT-20261226-050",
                    "avenue": "SO,LLC",
                    "isolation": "INTERNAL",
                    "qdrant_768d_indexing": False,
                }
            ]
        ),
    )
    assert opted_out["isolation"] == "INTERNAL"
    assert opted_out["is_client_isolated"] is False
    assert opted_out["qdrant_768d_indexing"] is False
    assert opted_out["allow_qdrant_768d"] is False
    assert opted_out["qdrant_collection"] == "BLOCKED"

    [allow_false] = _run_workflow_code_node(
        "WF_00_Intake_Router.json",
        "Normalize & Validate Intake",
        _run_guard_js(
            [
                {
                    "tenant_id": "spatialops",
                    "matter_id": "MAT-20261226-051",
                    "isolation": "INTERNAL",
                    "allow_qdrant_768d": False,
                }
            ]
        ),
    )
    assert allow_false["qdrant_768d_indexing"] is False
    assert allow_false["allow_qdrant_768d"] is False

    [fw_isolated] = _run_workflow_code_node(
        "WF_00_Intake_Router.json",
        "Normalize & Validate Intake",
        _run_guard_js(
            [
                {
                    "tenant_id": "spatialops",
                    "matter_id": "MAT-20261226-052",
                    "isolation": "INTERNAL",
                    "firewall_class": "CLIENT-ISOLATED",
                }
            ]
        ),
    )
    assert fw_isolated["isolation"] == "CLIENT-ISOLATED"
    assert fw_isolated["allow_qdrant_768d"] is False
    assert fw_isolated["qdrant_768d_indexing"] is False


def test_dynamic_intake_and_gmail_triage_evaluate_qdrant_opt_out() -> None:
    dyn_pre = _run_workflow_code_node(
        "Dynamic_Intake_Compiler.json",
        "Normalize Tier 1 Isolation",
        [
            {
                "Tenant ID": "spatialops",
                "Job ID": "MAT-20261226-060",
                "Entity": "SpatialOps, LLC",
                "Isolation Classification": "INTERNAL",
                "qdrant_768d_indexing": False,
            }
        ],
    )
    [dyn] = _run_guard_js(dyn_pre)
    assert dyn["isolation"] == "INTERNAL"
    assert dyn["is_internal_tenant"] is True
    assert dyn["qdrant_768d_indexing"] is False
    assert dyn["allow_qdrant_768d"] is False
    assert dyn["qdrant_collection"] == "BLOCKED"

    gmail_pre = _run_workflow_code_node(
        "Gmail_Important_Email_Triage.json",
        "Classify & Build Intake Envelope",
        [
            {
                "id": "msg-opt-out-1",
                "tenant_id": "spatialops",
                "isolation": "INTERNAL",
                "From": "ops@spatialops.example",
                "Subject": "Urgent internal status update",
                "snippet": "Action required on internal checklist",
                "qdrant_768d_indexing": False,
            }
        ],
    )
    [gmail] = _run_guard_js(gmail_pre)
    assert gmail["tenant_id"] == "spatialops"
    assert gmail["isolation"] == "INTERNAL"
    assert gmail["is_internal_tenant"] is True
    assert gmail["qdrant_768d_indexing"] is False
    assert gmail["allow_qdrant_768d"] is False
    assert gmail["qdrant_collection"] == "BLOCKED"

    # WhiteLabel email payload classifies as FieldIT and external through WF_Common_Isolation_Guard
    wl_pre = _run_workflow_code_node(
        "Gmail_Important_Email_Triage.json",
        "Classify & Build Intake Envelope",
        [
            {
                "id": "msg-wl-1",
                "tenant_id": "spatialops",
                "brand": "whitelabel",
                "isolation": "INTERNAL",
                "From": "ops@partner.example",
                "Subject": "Urgent partner update",
                "snippet": "Action required on site",
            }
        ],
    )
    [wl_guarded] = _run_guard_js(wl_pre)
    assert wl_guarded["is_fieldit"] is True
    assert wl_guarded["is_external_tenant"] is True
    assert wl_guarded["isolation"] == "CLIENT-ISOLATED"
    assert wl_guarded["qdrant_collection"] == "BLOCKED"


def test_assistant_query_qdrant_knowledge_enforces_internal_must_and_allow_gate() -> None:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")

    wf = json.loads(
        (REPO_ROOT / "n8n" / "SpatialOps_FlightDeck_Assistant.json").read_text(encoding="utf-8")
    )
    qdrant_node = next(n for n in wf["nodes"] if n.get("name") == "Query_Qdrant_Knowledge")
    expr = str(qdrant_node["parameters"]["jsonBody"]).strip()
    assert expr.startswith("={{") and expr.endswith("}}")
    js_expr = expr[3:-2].strip()

    harness = (
        "const allow = process.argv[1] === 'true';\n"
        "const $ = (name) => ({ first: () => ({ json: { allow_qdrant_768d: allow } }) });\n"
        "const $fromAI = () => 'laser tolerances';\n"
        "const out = (" + js_expr + ");\n"
        "process.stdout.write(out);\n"
    )
    allowed_body = json.loads(
        subprocess.run([node_bin, "-e", harness, "true"], capture_output=True, text=True, check=True).stdout
    )
    assert allowed_body["limit"] == 5
    assert {"key": "isolation", "match": {"value": "INTERNAL"}} in allowed_body["filter"]["must"]

    blocked_body = json.loads(
        subprocess.run([node_bin, "-e", harness, "false"], capture_output=True, text=True, check=True).stdout
    )
    assert blocked_body["limit"] == 0
    assert {"key": "isolation", "match": {"value": "INTERNAL"}} in blocked_body["filter"]["must"]
    assert len(blocked_body["filter"]["must"]) >= 2


def test_all_sixteen_guard_callers_have_isolation_if_gate_and_clean_rejection_branch() -> None:
    webhook_callers = {
        "FlightDeck_Deterministic_Doc_Auto_Draft.json",
        "SpatialOps_FlightDeck_Assistant.json",
        "SpatialOps_FlightDeck_Intake.json",
        "SpatialOps_FlightDeck_Typst_Print_Batch.json",
        "WF_00_Intake_Router.json",
        "WF_01_Lock_Gate_Planner.json",
        "WF_02c_Verified_Docs.json",
        "WF_03_Rev_Invoicer.json",
        "WF_04_Drive_Catalog.json",
        "WF_05_RSI_Audit.json",
    }
    non_webhook_callers = {
        "SpatialOps_FlightDeck_Telegram_Router.json",
        "WF_01b_Viability_Gate.json",
        "WF_02_Build_Executor.json",
        "WF_02b_Client_Dossier.json",
        "Dynamic_Intake_Compiler.json",
        "Gmail_Important_Email_Triage.json",
    }

    for fname in sorted(webhook_callers | non_webhook_callers):
        wf = json.loads((REPO_ROOT / "n8n" / fname).read_text(encoding="utf-8"))
        nodes_by_name = {n["name"]: n for n in wf["nodes"]}
        conns = wf["connections"]

        assert "Invoke Isolation Guard" in nodes_by_name, f"{fname} missing Invoke Isolation Guard"

        guard_targets = [e["node"] for e in conns["Invoke Isolation Guard"]["main"][0]]
        assert len(guard_targets) == 1, f"{fname} guard must route to a single IF gate"
        gate_name = guard_targets[0]
        assert gate_name in nodes_by_name, f"{fname} missing gate node {gate_name}"

        if_node = nodes_by_name[gate_name]
        assert if_node["type"] == "n8n-nodes-base.if"
        cond_json = json.dumps(if_node["parameters"]["conditions"])
        assert "rejected" in cond_json and "tenant_valid" in cond_json

        if_main = conns[gate_name]["main"]
        assert len(if_main) == 2 and if_main[0] and if_main[1]
        reject_target = if_main[1][0]["node"]
        reject_node = nodes_by_name[reject_target]

        # Rejection branch must be terminal (no downstream nodes, no stopAndError)
        assert reject_target not in conns or not conns[reject_target].get("main")
        assert reject_node["type"] != "n8n-nodes-base.stopAndError"

        if fname in webhook_callers:
            assert reject_node["type"] == "n8n-nodes-base.respondToWebhook"
            assert reject_node["parameters"]["options"]["responseCode"] in (400, 403)
            body = str(reject_node["parameters"]["responseBody"])
            assert "ok: false" in body
            assert "rejected: true" in body
            assert "tenant_valid: false" in body
        elif fname == "Dynamic_Intake_Compiler.json":
            assert reject_node["type"] == "n8n-nodes-base.form"
        elif fname == "SpatialOps_FlightDeck_Telegram_Router.json":
            assert reject_node["type"] == "n8n-nodes-base.telegram"
            reject_text = str(reject_node["parameters"].get("text") or "")
            assert "JSON.stringify" not in reject_text
            assert "$json.rawText" not in reject_text
            assert "/wo <tenant_id> <details>" in reject_text
        else:
            assert reject_node["type"] == "n8n-nodes-base.noOp"


@pytest.mark.parametrize(
    "raw_iso",
    ["CLIENT_ISOLATED", "client_isolated", "client-isolated", "[CLIENT-ISOLATED]", "UNKNOWN"],
)
def test_guard_flags_non_canonical_inputs_while_emitting_canonical_client_isolated(raw_iso: str) -> None:
    [res] = _run_guard_js([{"tenant_id": "spatialops", "isolation": raw_iso}])
    assert res["isolation"] == "CLIENT-ISOLATED"
    assert res["classification"] == "CLIENT-ISOLATED"
    assert res["isolated"] is True
    assert res["non_canonical_isolation"] is True
    assert res["isolation_warning"] == "non_canonical_isolation_input"
    assert res["raw_isolation_input"] == raw_iso.strip()


@pytest.mark.parametrize("canonical_iso", ["CLIENT-ISOLATED", "INTERNAL"])
def test_guard_does_not_flag_canonical_isolation_inputs(canonical_iso: str) -> None:
    [res] = _run_guard_js([{"tenant_id": "spatialops", "isolation": canonical_iso}])
    assert res["isolation"] == canonical_iso
    assert res["non_canonical_isolation"] is False
    assert "isolation_warning" not in res


def _run_telegram_parse_command(
    text: str,
    *,
    user_id: int = 7935209535,
    chat_id: int = 7935209535,
    username: str = "operator",
) -> list[dict[str, Any]]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    wf = json.loads((REPO_ROOT / "n8n" / "SpatialOps_FlightDeck_Telegram_Router.json").read_text(encoding="utf-8"))
    js_code = next(
        str(n["parameters"]["jsCode"])
        for n in wf["nodes"]
        if n.get("name") == "Parse Command" and n.get("type") == "n8n-nodes-base.code"
    )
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


def test_telegram_router_wo_passes_isolation_guard_with_explicit_external_tenant() -> None:
    [parsed] = _run_telegram_parse_command("/wo acme-fieldit Replace AP at Site 4")
    assert parsed["command"] == "/wo"
    assert parsed["tenant_id"] == "acme-fieldit"
    assert parsed["args"] == "Replace AP at Site 4"
    assert parsed["avenue"] == "FieldIT"
    assert parsed["isolation"] == "CLIENT-ISOLATED"

    [guarded] = _run_guard_js([parsed])
    assert guarded["ok"] is True
    assert guarded["rejected"] is False
    assert guarded["tenant_valid"] is True
    assert guarded["tenant_id"] == "acme-fieldit"
    assert guarded["is_internal_tenant"] is False
    assert guarded["is_external_tenant"] is True
    assert guarded["is_fieldit"] is True
    assert guarded["tenant_vault_collection"] == "tenant_acme-fieldit_768d"
    assert guarded["internal_connectors_allowed"] is False
    assert guarded["isolation"] == "CLIENT-ISOLATED"
    assert guarded["qdrant_collection"] == "BLOCKED"


@pytest.mark.parametrize(
    "wo_cmd",
    [
        "/wo",
        "/wo   ",
        "/wo ../evil Replace AP",
        "/wo bad/tenant Replace AP",
    ],
)
def test_telegram_router_wo_rejects_missing_or_malformed_tenant_in_guard(wo_cmd: str) -> None:
    [parsed] = _run_telegram_parse_command(wo_cmd)
    assert parsed["command"] == "/wo"

    [guarded] = _run_guard_js([parsed])
    assert guarded["ok"] is False
    assert guarded["rejected"] is True
    assert guarded["tenant_valid"] is False
    assert guarded["is_internal_tenant"] is False
    assert guarded["tenant_id"] is None
    assert guarded["tenant_vault_collection"] == "BLOCKED"
    assert guarded["internal_connectors_allowed"] is False
    assert guarded["isolation"] == "CLIENT-ISOLATED"


@pytest.mark.parametrize(
    "wo_cmd",
    [
        "/wo spatialops Replace AP at Site 4",
        "/wo SPATIALOPS Replace AP at Site 4",
        "/wo slcreations Replace AP",
        "/wo defiant-fungi Replace AP",
        "/wo internal Replace AP",
    ],
)
def test_telegram_router_wo_flags_internal_tenant_for_wo_gate_rejection(wo_cmd: str) -> None:
    [parsed] = _run_telegram_parse_command(wo_cmd)
    assert parsed["command"] == "/wo"
    assert parsed["avenue"] == "FieldIT"

    [guarded] = _run_guard_js([parsed])
    assert guarded["rejected"] is False
    assert guarded["tenant_valid"] is True
    assert guarded["is_internal_tenant"] is True
    assert guarded["is_external_tenant"] is True
    assert guarded["is_fieldit"] is True
    assert guarded["internal_connectors_allowed"] is False
    assert guarded["isolation"] == "CLIENT-ISOLATED"
    assert guarded["qdrant_collection"] == "BLOCKED"


def test_telegram_router_preserves_internal_commands_and_allowlists() -> None:
    # Unauthorized user/chat is still dropped
    assert _run_telegram_parse_command("/status", user_id=999999, chat_id=999999) == []

    for cmd in ("/status", "/flightdeck", "/help", "/reinject MAT-20261230-001"):
        [parsed] = _run_telegram_parse_command(cmd)
        assert parsed["tenant_id"] == "spatialops"
        [guarded] = _run_guard_js([parsed])
        assert guarded["rejected"] is False
        assert guarded["tenant_valid"] is True
        assert guarded["is_internal_tenant"] is True
        assert guarded["tenant_id"] == "spatialops"
