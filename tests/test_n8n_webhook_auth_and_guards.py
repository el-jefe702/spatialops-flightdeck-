"""Tests for n8n webhook header auth, Telegram allowlist, /reinject matterId guard, and Job ID path-traversal guards."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TELEGRAM_ROUTER_PATH = REPO_ROOT / "n8n" / "SpatialOps_FlightDeck_Telegram_Router.json"
INTAKE_COMPILER_PATH = REPO_ROOT / "n8n" / "Dynamic_Intake_Compiler.json"
SMOKE_TEST_PATH = REPO_ROOT / "scripts" / "n8n_webhook_smoke_test.py"

EXPECTED_ERROR_WORKFLOW_ID = "51wm6aCPgbnUSRSC"
AUTHORIZED_OPERATOR_ID = 7935209535


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _get_node(wf: dict[str, Any], name: str) -> dict[str, Any]:
    for node in wf["nodes"]:
        if node.get("name") == name:
            return node
    raise AssertionError(f"Node {name!r} not found in workflow {wf.get('name')!r}")


def _run_code_node(
    js_code: str,
    items: list[dict[str, Any]],
    *,
    static_data: dict[str, Any] | None = None,
    node_refs: dict[str, list[dict[str, Any]]] | None = None,
) -> subprocess.CompletedProcess[str]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")

    payload = {
        "items": items,
        "staticData": static_data or {},
        "nodeRefs": node_refs or {},
    }
    harness = (
        "const cfg = JSON.parse(process.argv[1]);\n"
        "const inputItems = cfg.items.map(j => ({ json: j }));\n"
        "const $input = { all: () => inputItems, first: () => inputItems[0], item: inputItems[0] };\n"
        "const $getWorkflowStaticData = () => cfg.staticData;\n"
        "const $ = (name) => ({\n"
        "  first: () => ((cfg.nodeRefs[name] || [])[0] ? { json: cfg.nodeRefs[name][0] } : undefined),\n"
        "  all: () => (cfg.nodeRefs[name] || []).map(j => ({ json: j })),\n"
        "});\n"
        "const fn = new Function('$input', '$getWorkflowStaticData', '$', " + json.dumps(js_code) + ");\n"
        "const out = fn($input, $getWorkflowStaticData, $);\n"
        "process.stdout.write(JSON.stringify(out.map(x => x.json)));\n"
    )
    return subprocess.run(
        [node_bin, "-e", harness, json.dumps(payload)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_telegram_router_workflow_auth_and_structure() -> None:
    wf = _load_json(TELEGRAM_ROUTER_PATH)
    assert wf["id"] == "DZxpSzSI3BSRl6LW"
    assert wf["settings"]["errorWorkflow"] == EXPECTED_ERROR_WORKFLOW_ID

    # All outbound webhook HTTP nodes must enforce generic httpHeaderAuth
    # without committing live credential blocks/IDs to Git.
    expected_auth_nodes = [
        "HTTP /intake",
        "HTTP /wo",
        "HTTP /lock",
        "HTTP /quote",
        "HTTP /docs",
        "HTTP /reinject",
        "HTTP /catalog",
        "HTTP /audit",
    ]
    for node_name in expected_auth_nodes:
        node = _get_node(wf, node_name)
        assert node["parameters"]["authentication"] == "genericCredentialType"
        assert node["parameters"]["genericAuthType"] == "httpHeaderAuth"
        assert "credentials" not in node

    # /reinject branch must pass through Valid Reinject Matter ID? before HTTP /reinject
    router_outputs = wf["connections"]["Command Router"]["main"]
    reinject_targets = [conn["node"] for conn in router_outputs[6]]
    assert reinject_targets == ["Valid Reinject Matter ID?"]

    gate_outputs = wf["connections"]["Valid Reinject Matter ID?"]["main"]
    assert [conn["node"] for conn in gate_outputs[0]] == ["HTTP /reinject"]
    assert [conn["node"] for conn in gate_outputs[1]] == ["Reply Invalid /reinject"]

    # No Telegram reply node should dump raw JSON.stringify($json.error)
    for node in wf["nodes"]:
        if node.get("type") == "n8n-nodes-base.telegram":
            text_expr = str(node.get("parameters", {}).get("text", ""))
            assert "JSON.stringify($json.error)" not in text_expr

    # n8n v2 Code node safety: no process.env
    parse_js = _get_node(wf, "Parse Command")["parameters"]["jsCode"]
    assert "process.env" not in parse_js


@pytest.mark.parametrize(
    "message",
    [
        {"chat": {"id": 999999999}, "from": {"id": AUTHORIZED_OPERATOR_ID}, "text": "/status"},
        {"chat": {"id": AUTHORIZED_OPERATOR_ID}, "from": {"id": 111111111}, "text": "/status"},
        {"chat": {"id": 999999999}, "from": {"id": 111111111}, "text": "/docs MAT-20261226-001"},
        {"chat": {"id": AUTHORIZED_OPERATOR_ID}, "text": "/status"},
        {"from": {"id": AUTHORIZED_OPERATOR_ID}, "text": "/status"},
        {},
    ],
)
def test_telegram_parse_command_drops_unlisted_senders(message: dict[str, Any]) -> None:
    wf = _load_json(TELEGRAM_ROUTER_PATH)
    parse_js = _get_node(wf, "Parse Command")["parameters"]["jsCode"]
    proc = _run_code_node(parse_js, [{"message": message}])
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == []


def test_telegram_parse_command_accepts_authorized_sender_and_validates_reinject() -> None:
    wf = _load_json(TELEGRAM_ROUTER_PATH)
    parse_js = _get_node(wf, "Parse Command")["parameters"]["jsCode"]

    # Valid /reinject
    proc_ok = _run_code_node(
        parse_js,
        [
            {
                "message": {
                    "chat": {"id": AUTHORIZED_OPERATOR_ID},
                    "from": {"id": AUTHORIZED_OPERATOR_ID, "username": "operator"},
                    "text": "/reinject MAT-20261226-001",
                }
            }
        ],
    )
    assert proc_ok.returncode == 0, proc_ok.stderr
    [out_ok] = json.loads(proc_ok.stdout)
    assert out_ok["command"] == "/reinject"
    assert out_ok["matterId"] == "MAT-20261226-001"
    assert out_ok["matterIdValid"] is True
    assert "rejectionMessage" not in out_ok

    # Path traversal / malformed /reinject
    for bad_matter_id in ("../admin", "MAT-2026-BAD", "MAT-20261226-001/../../etc", ""):
        proc_bad = _run_code_node(
            parse_js,
            [
                {
                    "message": {
                        "chat": {"id": AUTHORIZED_OPERATOR_ID},
                        "from": {"id": AUTHORIZED_OPERATOR_ID, "username": "operator"},
                        "text": f"/reinject {bad_matter_id}".strip(),
                    }
                }
            ],
        )
        assert proc_bad.returncode == 0, proc_bad.stderr
        [out_bad] = json.loads(proc_bad.stdout)
        assert out_bad["command"] == "/reinject"
        assert out_bad["matterIdValid"] is False
        assert "MAT-YYYYMMDD-NNN" in out_bad["rejectionMessage"]


def test_dynamic_intake_compiler_structure_and_error_workflow() -> None:
    wf = _load_json(INTAKE_COMPILER_PATH)
    assert wf["id"] == "r8bbxVY8HSCuIl66"
    assert wf["settings"]["errorWorkflow"] == EXPECTED_ERROR_WORKFLOW_ID

    norm_js = _get_node(wf, "Normalize Tier 1 Isolation")["parameters"]["jsCode"]
    merge_js = _get_node(wf, "Merge Intake JSON")["parameters"]["jsCode"]
    assert "process.env" not in norm_js
    assert "process.env" not in merge_js


@pytest.mark.parametrize(
    "bad_job_id",
    [
        "../etc/passwd",
        "../../secret",
        "foo/bar",
        "foo\\bar",
        "",
        "   ",
        "A" * 65,
        "MAT-20261226-001;rm -rf /",
    ],
)
def test_dynamic_intake_compiler_rejects_traversal_job_id(bad_job_id: str) -> None:
    wf = _load_json(INTAKE_COMPILER_PATH)
    norm_js = _get_node(wf, "Normalize Tier 1 Isolation")["parameters"]["jsCode"]
    merge_js = _get_node(wf, "Merge Intake JSON")["parameters"]["jsCode"]

    tier1 = {
        "Tenant ID": "spatialops",
        "Job ID": bad_job_id,
        "Entity": "SpatialOps, LLC",
        "Isolation Classification": "CLIENT-ISOLATED",
        "Project Title": "Test",
    }

    proc_norm = _run_code_node(norm_js, [tier1])
    assert proc_norm.returncode != 0
    assert "Invalid Job ID" in proc_norm.stderr

    proc_merge = _run_code_node(
        merge_js,
        [{"extra": "value"}],
        node_refs={"Page 1 - Tier 1 Baseline": [tier1]},
    )
    assert proc_merge.returncode != 0
    assert "Invalid Job ID" in proc_merge.stderr


def test_dynamic_intake_compiler_accepts_safe_job_id() -> None:
    wf = _load_json(INTAKE_COMPILER_PATH)
    norm_js = _get_node(wf, "Normalize Tier 1 Isolation")["parameters"]["jsCode"]
    merge_js = _get_node(wf, "Merge Intake JSON")["parameters"]["jsCode"]
    assert "INTERNAL_TENANT_IDS" not in merge_js
    assert "Normalize Tier 1 Isolation" in merge_js

    tier1 = {
        "Tenant ID": "spatialops",
        "Job ID": "MAT-20261226-001",
        "Entity": "SpatialOps, LLC",
        "Isolation Classification": "CLIENT-ISOLATED",
        "Project Title": "Safe Job",
    }
    proc_norm = _run_code_node(norm_js, [tier1])
    assert proc_norm.returncode == 0, proc_norm.stderr
    norm_items = json.loads(proc_norm.stdout)

    proc = _run_code_node(
        merge_js,
        [{"tier2_field": "ok"}],
        node_refs={
            "Page 1 - Tier 1 Baseline": [tier1],
            "Normalize Tier 1 Isolation": norm_items,
        },
    )
    assert proc.returncode == 0, proc.stderr
    [out] = json.loads(proc.stdout)
    assert out["tenant_id"] == "spatialops"
    assert out["is_external_tenant"] is False
    assert out["job_id"] == "MAT-20261226-001"
    assert out["compiled_pdf"] == "/data/compiled/spatialops/MAT-20261226-001.pdf"

    # Without Normalize Tier 1 Isolation output, Merge Intake JSON fails closed
    proc_bypass = _run_code_node(
        merge_js,
        [{"tier2_field": "ok"}],
        node_refs={
            "Page 1 - Tier 1 Baseline": [
                {**tier1, "Isolation Classification": "INTERNAL"}
            ]
        },
    )
    assert proc_bypass.returncode == 0, proc_bypass.stderr
    [bypass_out] = json.loads(proc_bypass.stdout)
    assert bypass_out["is_external_tenant"] is True
    assert bypass_out["isolation"] == "CLIENT-ISOLATED"


def test_webhook_smoke_test_covers_all_five_stage_webhooks() -> None:
    content = SMOKE_TEST_PATH.read_text(encoding="utf-8")
    for path in (
        "/webhook/wf-01-lock-gate",
        "/webhook/wf-02c-docs",
        "/webhook/wf-03-quote",
        "/webhook/wf-04-catalog",
        "/webhook/wf-05-audit",
    ):
        assert path in content, f"Missing smoke-test coverage for {path}"
