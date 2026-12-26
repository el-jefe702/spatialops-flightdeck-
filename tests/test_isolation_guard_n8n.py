"""Tests for WF_Common_Isolation_Guard n8n sub-workflow contract and fail-closed logic."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GUARD_WORKFLOW_PATH = REPO_ROOT / "n8n" / "WF_Common_Isolation_Guard.json"


def _load_guard_workflow() -> Dict[str, Any]:
    return json.loads(GUARD_WORKFLOW_PATH.read_text(encoding="utf-8"))


def _get_guard_js_code() -> str:
    wf = _load_guard_workflow()
    for node in wf["nodes"]:
        if node.get("type") == "n8n-nodes-base.code":
            return str(node["parameters"]["jsCode"])
    raise AssertionError("Code node not found in WF_Common_Isolation_Guard.json")


def _run_guard_js(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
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
def test_guard_fails_closed_to_client_isolated(payload: Dict[str, Any]) -> None:
    [res] = _run_guard_js([payload])
    assert res["isolation"] == "CLIENT-ISOLATED"
    assert res["classification"] == "CLIENT-ISOLATED"
    assert res["isolated"] is True
    assert res["client_isolated"] is True
    assert res["is_client_isolated"] is True
    assert res["qdrant_768d_indexing"] is False
    assert res["allow_qdrant_768d"] is False
    assert res["qdrant_allowed"] is False
    assert res["qdrant_collection"] == "BLOCKED"
    assert res["isolation_guard_applied"] is True


def test_guard_blocks_qdrant_when_internal_opts_out() -> None:
    for opt_out in (
        {"isolation": "INTERNAL", "qdrant_768d_indexing": False},
        {"isolation": "internal", "qdrant_768d_indexing": "false"},
        {"isolation": "INTERNAL", "allow_qdrant_768d": False},
        {"body": {"isolation": "INTERNAL", "qdrant_768d_indexing": False, "matter_id": "MAT-20261225-010"}},
    ):
        [res] = _run_guard_js([opt_out])
        assert res["isolation"] == "INTERNAL"
        assert res["isolated"] is False
        assert res["qdrant_768d_indexing"] is False
        assert res["allow_qdrant_768d"] is False
        assert res["qdrant_allowed"] is False
        assert res["qdrant_collection"] == "BLOCKED"


def test_guard_allows_qdrant_only_for_explicit_internal_without_opt_out() -> None:
    for payload in (
        {"isolation": "INTERNAL", "matter_id": "MAT-20261225-020"},
        {"isolation": "  internal  ", "qdrant_768d_indexing": True},
        {"classification": "[INTERNAL]"},
        {"body": {"isolation": "INTERNAL", "entity": "SpatialOps, LLC"}},
    ):
        [res] = _run_guard_js([payload])
        assert res["isolation"] == "INTERNAL"
        assert res["isolated"] is False
        assert res["qdrant_768d_indexing"] is True
        assert res["allow_qdrant_768d"] is True
        assert res["qdrant_allowed"] is True
        assert res["qdrant_collection"] == "drive_knowledge_768d"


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
        {"body": {"avenue": "FieldIT", "isolation": "INTERNAL", "tenant_id": "acme_it"}},
    ],
)
def test_guard_forces_fieldit_to_client_isolated_unconditionally(payload: Dict[str, Any]) -> None:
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
    payload: Dict[str, Any] = {"avenue": "FieldIT", "isolation": "INTERNAL"}
    if bad_tenant is not None:
        payload["tenant_id"] = bad_tenant
    [res] = _run_guard_js([payload])
    assert res["is_fieldit"] is True
    assert res["isolation"] == "CLIENT-ISOLATED"
    assert res["qdrant_collection"] == "BLOCKED"
    assert res["tenant_id"] is None
    assert res["tenant_id_valid"] is False
    assert res["tenant_vault_collection"] == "BLOCKED"

