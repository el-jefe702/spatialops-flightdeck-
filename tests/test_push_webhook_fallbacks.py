"""Unit tests for Stage 03/04 push webhook fallbacks, tenant header propagation, and WF_03_Rev_Invoicer contract."""
from __future__ import annotations

import ast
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
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from backend import integrations

N8N_DIR = REPO_ROOT / "n8n"


class _FakeHttpResponse:
    def __init__(self, status: int = 200, body: bytes = b'{"ok":true}') -> None:
        self.status = status
        self._body = body

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, *args: Any) -> bool:
        return False

    def read(self) -> bytes:
        return self._body


def _mock_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))
        ],
    )


def _clear_n8n_auth_and_oauth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "GMAIL_ACCESS_TOKEN",
        "GDRIVE_ACCESS_TOKEN",
        "N8N_BASE_URL",
        "N8N_PUSH_WEBHOOK_URL",
        "N8N_WEBHOOK_ALLOWED_HOSTS",
        "N8N_INTERNAL_SERVICE_TOKEN",
        "N8N_WEBHOOK_TOKEN",
        "N8N_OIDC_TOKEN_URL",
        "N8N_OIDC_CLIENT_ID",
        "N8N_OIDC_CLIENT_SECRET",
        "OIDC_TOKEN_URL",
        "OIDC_CLIENT_ID",
        "OIDC_CLIENT_SECRET",
        "FLIGHTDECK_API_TOKEN",
        "FLIGHTDECK_DEFAULT_TENANT_ID",
    ):
        monkeypatch.delenv(var, raising=False)


def _run_wf_code_node(workflow_filename: str, node_name: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    wf = json.loads((N8N_DIR / workflow_filename).read_text(encoding="utf-8"))
    js_code = next(
        str(n["parameters"]["jsCode"])
        for n in wf["nodes"]
        if n.get("name") == node_name and n.get("type") == "n8n-nodes-base.code"
    )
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


def _eval_if_node(workflow_filename: str, node_name: str, item: dict[str, Any]) -> bool:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    wf = json.loads((N8N_DIR / workflow_filename).read_text(encoding="utf-8"))
    node = next(n for n in wf["nodes"] if n.get("name") == node_name)
    conditions = node["parameters"]["conditions"]["conditions"]
    results: list[bool] = []
    for cond in conditions:
        expr_raw = str(cond["leftValue"]).strip()
        assert expr_raw.startswith("={{") and expr_raw.endswith("}}")
        expr = expr_raw[3:-2].strip()
        harness = (
            "const $json = JSON.parse(process.argv[1]);\n"
            "const fn = new Function('$json', 'return (' + process.argv[2] + ');');\n"
            "process.stdout.write(JSON.stringify(Boolean(fn($json))));\n"
        )
        proc = subprocess.run(
            [node_bin, "-e", harness, json.dumps(item), expr],
            capture_output=True,
            text=True,
            check=True,
        )
        results.append(json.loads(proc.stdout) is bool(cond["rightValue"]))
    return all(results)


def test_dispatch_tenant_n8n_workflow_propagates_all_tenant_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_n8n_auth_and_oauth_env(monkeypatch)
    _mock_public_dns(monkeypatch)
    monkeypatch.setenv("N8N_BASE_URL", "https://n8n.spatialops.llc")
    monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", "svc-tok-123")

    sent: list[urllib.request.Request] = []
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=6: (sent.append(req), _FakeHttpResponse())[1],
    )

    res_int = integrations.dispatch_tenant_n8n_workflow(
        "wf-03-quote",
        "spatialops",
        {"matter_id": "MAT-20261231-001", "isolation": "INTERNAL"},
        entity="SpatialOps, LLC",
    )
    assert res_int["mode"] == "n8n_webhook"
    assert len(sent) == 1
    assert sent[0].full_url == "https://n8n.spatialops.llc/webhook/wf-03-quote"
    assert sent[0].get_header("X-tenant-id") == "spatialops"
    assert sent[0].get_header("X-flightdeck-tenant-id") == "spatialops"
    assert sent[0].get_header("X-tenant-scope") == "internal"

    sent.clear()
    res_ext = integrations.dispatch_tenant_n8n_workflow(
        "wf-04-catalog",
        "tenant-acme-01",
        {"matter_id": "MAT-20261231-002", "isolation": "INTERNAL"},
        entity="FieldIT-WhiteLabel",
    )
    assert res_ext["mode"] == "n8n_webhook"
    assert len(sent) == 1
    assert sent[0].full_url == "https://n8n.spatialops.llc/webhook/wf-04-catalog"
    assert sent[0].get_header("X-tenant-id") == "tenant-acme-01"
    assert sent[0].get_header("X-flightdeck-tenant-id") == "tenant-acme-01"
    assert sent[0].get_header("X-tenant-scope") == "external"


def test_create_gmail_draft_fallback_dispatches_flat_payload_to_wf03_and_passes_wf03_nodes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_n8n_auth_and_oauth_env(monkeypatch)
    _mock_public_dns(monkeypatch)
    monkeypatch.setenv("N8N_PUSH_WEBHOOK_URL", "https://n8n.spatialops.llc/webhook/push")
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "wh-secret-03")

    sent: list[urllib.request.Request] = []
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=6: (sent.append(req), _FakeHttpResponse())[1],
    )

    pdf_path = tmp_path / "INV-MAT-20261231-001_v1.0.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")

    draft_payload = {
        "matter_id": "MAT-20261231-001",
        "tenant_id": "spatialops",
        "brand": "SpatialOps, LLC",
        "to": "ops@spatialops.llc",
        "mode": "PLAIN_TEXT",
        "net_total": 1450.5,
        "subtotal": 1600.0,
        "subject": "[SpatialOps, LLC] Invoice INV-MAT-20261231-001 · Net Total $1,450.50",
        "body": "Hello,\n\nAttached is invoice INV-MAT-20261231-001.pdf.\n\nThank you,\nSpatialOps, LLC",
        "isolated": False,
        "classification": "INTERNAL",
    }

    res = integrations.create_gmail_draft(draft_payload, str(pdf_path), isolated=False)
    assert res["mode"] == "n8n_webhook"
    assert len(sent) == 1
    req = sent[0]
    assert req.full_url == "https://n8n.spatialops.llc/webhook/wf-03-quote"
    assert req.get_header("Authorization") == "Bearer wh-secret-03"
    assert req.get_header("X-tenant-id") == "spatialops"
    assert req.get_header("X-flightdeck-tenant-id") == "spatialops"
    assert req.get_header("X-tenant-scope") == "internal"

    dispatched = json.loads(req.data.decode("utf-8"))
    assert "action" not in dispatched
    assert "draft" not in dispatched
    assert dispatched["matter_id"] == "MAT-20261231-001"
    assert dispatched["tenant_id"] == "spatialops"
    assert dispatched["entity"] == "SpatialOps, LLC"
    assert dispatched["to"] == "ops@spatialops.llc"
    assert dispatched["mode"] == "MODE_2_CLOSEOUT"
    assert dispatched["gross_amount"] == 1450.5
    assert dispatched["subject"] == draft_payload["subject"]
    assert dispatched["body"] == draft_payload["body"]
    assert dispatched["create_gmail_draft"] is True

    # Verify the dispatched payload passes WF_Common_Isolation_Guard -> WF_03_Rev_Invoicer
    [guarded] = _run_wf_code_node(
        "WF_Common_Isolation_Guard.json",
        "Normalize & Enforce Fail-Closed Isolation",
        [{"headers": {"x-tenant-id": "spatialops"}, "body": dispatched}],
    )
    assert guarded["tenant_valid"] is True
    assert guarded["invalid_matter_id"] is False
    assert guarded["isolation"] == "INTERNAL"

    [checked] = _run_wf_code_node("WF_03_Rev_Invoicer.json", "Guardrail & Boundary Check", [guarded])
    assert _eval_if_node("WF_03_Rev_Invoicer.json", "Valid Matter ID?", checked) is True

    [computed] = _run_wf_code_node("WF_03_Rev_Invoicer.json", "Compute Invoice & Draft Payload", [checked])
    assert computed["subject"] == draft_payload["subject"]
    assert computed["message"] == draft_payload["body"]
    assert computed["create_gmail_draft"] is True
    assert _eval_if_node("WF_03_Rev_Invoicer.json", "Create Gmail Draft?", computed) is True


def test_sync_drive_catalog_fallback_dispatches_flat_payload_to_wf04_and_deduplicates_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_n8n_auth_and_oauth_env(monkeypatch)
    _mock_public_dns(monkeypatch)
    monkeypatch.setenv("N8N_BASE_URL", "https://n8n.spatialops.llc")
    monkeypatch.setenv("N8N_INTERNAL_SERVICE_TOKEN", "svc-secret-04")

    sent: list[urllib.request.Request] = []
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=6: (sent.append(req), _FakeHttpResponse())[1],
    )

    manifest_path = tmp_path / "MAT-20261231-002_catalog_manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")

    manifest = {
        "matter_id": "MAT-20261231-002",
        "tenant_id": "spatialops",
        "entity": "SpatialOps, LLC",
        "isolated": False,
        "classification": "INTERNAL",
        "qdrant_768d_indexing": True,
        "qdrant_collection": "drive_knowledge_768d",
        "qdrant_firewall": "ALLOWED",
        "drive_path": "/INTERNAL/MAT-20261231-002/",
        "artifacts": [
            {"file": "deliverables/brief.pdf", "sha256_prefix": "aaa111bbb222ccc3", "bytes": 1024},
            {"file": "deliverables/brief_copy.pdf", "sha256_prefix": "aaa111bbb222ccc3", "bytes": 1024},
            {"file": "deliverables/spec.pdf", "sha256_prefix": "ddd444eee555fff6", "bytes": 2048},
        ],
    }

    res = integrations.sync_drive_catalog(manifest, str(manifest_path), isolated=False)
    assert res["mode"] == "n8n_webhook"
    assert len(sent) == 1
    req = sent[0]
    assert req.full_url == "https://n8n.spatialops.llc/webhook/wf-04-catalog"
    assert req.get_header("Authorization") == "Bearer svc-secret-04"
    assert req.get_header("X-tenant-id") == "spatialops"
    assert req.get_header("X-flightdeck-tenant-id") == "spatialops"
    assert req.get_header("X-tenant-scope") == "internal"

    dispatched = json.loads(req.data.decode("utf-8"))
    assert "action" not in dispatched
    assert "manifest" not in dispatched
    assert dispatched["matter_id"] == "MAT-20261231-002"
    assert dispatched["tenant_id"] == "spatialops"
    assert dispatched["entity"] == "SpatialOps, LLC"
    assert dispatched["isolated"] is False
    assert dispatched["classification"] == "INTERNAL"
    assert dispatched["qdrant_768d_indexing"] is True
    assert dispatched["qdrant_collection"] == "drive_knowledge_768d"
    assert dispatched["drive_path"] == "/INTERNAL/MAT-20261231-002/"
    assert dispatched["manifest_filename"] == "MAT-20261231-002_catalog_manifest.json"
    assert len(dispatched["files"]) == 3
    assert dispatched["files"][0] == {
        "name": "deliverables/brief.pdf",
        "sha256": "aaa111bbb222ccc3",
        "bytes": 1024,
    }

    # Verify the dispatched payload passes WF_Common_Isolation_Guard -> WF_04_Drive_Catalog
    [guarded] = _run_wf_code_node(
        "WF_Common_Isolation_Guard.json",
        "Normalize & Enforce Fail-Closed Isolation",
        [{"headers": {"x-tenant-id": "spatialops"}, "body": dispatched}],
    )
    assert guarded["tenant_valid"] is True
    assert guarded["invalid_matter_id"] is False
    assert guarded["isolation"] == "INTERNAL"
    assert guarded["qdrant_768d_indexing"] is True

    [checked] = _run_wf_code_node("WF_04_Drive_Catalog.json", "Guardrail & Boundary Check", [guarded])
    assert _eval_if_node("WF_04_Drive_Catalog.json", "Valid Matter ID?", checked) is True

    [cataloged] = _run_wf_code_node("WF_04_Drive_Catalog.json", "Drive Org & Dedup Engine", [checked])
    assert cataloged["unique_count"] == 2
    assert cataloged["duplicate_count"] == 1
    assert cataloged["qdrant_768d_indexing"] is True
    assert cataloged["rag_copy_allowed"] is True


def test_fallbacks_stay_local_staged_when_n8n_unconfigured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_n8n_auth_and_oauth_env(monkeypatch)

    def _fail_urlopen(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("urlopen must not be called when n8n webhook connectivity is unconfigured")

    monkeypatch.setattr(urllib.request, "urlopen", _fail_urlopen)

    pdf_path = tmp_path / "inv.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")

    gmail_res = integrations.create_gmail_draft(
        {
            "matter_id": "MAT-20261231-003",
            "tenant_id": "spatialops",
            "entity": "SpatialOps, LLC",
            "subject": "Subj",
            "body": "Body",
            "isolated": False,
            "classification": "INTERNAL",
        },
        str(pdf_path),
        isolated=False,
    )
    assert gmail_res["mode"] == "local_staged"

    drive_res = integrations.sync_drive_catalog(
        {
            "matter_id": "MAT-20261231-003",
            "tenant_id": "spatialops",
            "entity": "SpatialOps, LLC",
            "isolated": False,
            "classification": "INTERNAL",
            "qdrant_firewall": "ALLOWED",
        },
        str(manifest_path),
        isolated=False,
    )
    assert drive_res["mode"] == "local_staged"


@pytest.mark.parametrize(
    "payload",
    [
        {"tenant_id": "tenant-external-99", "entity": "SpatialOps, LLC", "classification": "INTERNAL"},
        {"tenant_id": "spatialops", "entity": "FieldIT-WhiteLabel", "classification": "INTERNAL"},
        {"tenant_id": "spatialops", "entity": "SpatialOps, LLC", "classification": "CLIENT-ISOLATED"},
        {"tenant_id": "spatialops", "entity": "SpatialOps, LLC", "isolated": True},
    ],
)
def test_fallbacks_block_isolated_and_external_payloads_before_webhook_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: dict[str, Any]
) -> None:
    _clear_n8n_auth_and_oauth_env(monkeypatch)
    monkeypatch.setenv("N8N_BASE_URL", "https://n8n.spatialops.llc")
    monkeypatch.setenv("N8N_WEBHOOK_TOKEN", "wh-secret")

    def _fail_urlopen(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Outbound webhook call must never occur for isolated or external payloads")

    monkeypatch.setattr(urllib.request, "urlopen", _fail_urlopen)

    gmail_res = integrations.create_gmail_draft(
        {**payload, "matter_id": "MAT-20261231-004", "subject": "S", "body": "B"},
        str(tmp_path / "inv.pdf"),
        isolated=False,
    )
    assert gmail_res["mode"] == "blocked_client_isolated"
    assert gmail_res["status"] == "BLOCKED"

    drive_res = integrations.sync_drive_catalog(
        {**payload, "matter_id": "MAT-20261231-004"},
        str(tmp_path / "manifest.json"),
        isolated=False,
    )
    assert drive_res["mode"] == "blocked_client_isolated"
    assert drive_res["status"] == "BLOCKED"


def test_wf03_compute_invoice_preserves_caller_subject_body_and_falls_back_when_omitted() -> None:
    base_item = {
        "tenant_id": "spatialops",
        "entity": "SpatialOps, LLC",
        "matter_id": "MAT-20261231-005",
        "mode": "MODE_2_CLOSEOUT",
        "gross_amount": 925.0,
        "to": "billing@spatialops.llc",
        "create_gmail_draft": True,
        "isolation": "INTERNAL",
        "classification": "INTERNAL",
        "isolated": False,
        "isolation_guard_applied": True,
        "is_external_tenant": False,
        "is_fieldit": False,
        "internal_connectors_allowed": True,
    }

    # 1. Caller-provided subject and body are preserved
    [with_caller] = _run_wf_code_node(
        "WF_03_Rev_Invoicer.json",
        "Compute Invoice & Draft Payload",
        [{**base_item, "subject": "  Custom Invoice Subject  ", "body": "  Custom line 1\nCustom line 2  "}],
    )
    assert with_caller["subject"] == "Custom Invoice Subject"
    assert with_caller["message"] == "Custom line 1\nCustom line 2"
    assert with_caller["create_gmail_draft"] is True

    # 2. Omitted or whitespace-only subject and body fall back to generated summary text
    for empty_override in ({}, {"subject": "", "body": "   "}, {"subject": None, "body": None}):
        [fallback] = _run_wf_code_node(
            "WF_03_Rev_Invoicer.json",
            "Compute Invoice & Draft Payload",
            [{**base_item, **empty_override}],
        )
        assert fallback["subject"] == "SpatialOps, LLC | Closeout Invoice \u2014 MAT-20261231-005"
        assert "Gross: $925.00" in fallback["message"]
        assert "Draft created automatically by WF_03_Rev_Invoicer." in fallback["message"]

    # 3. Invalid matter_id fails Valid Matter ID? gate
    [bad_guarded] = _run_wf_code_node(
        "WF_Common_Isolation_Guard.json",
        "Normalize & Enforce Fail-Closed Isolation",
        [{"body": {"tenant_id": "spatialops", "isolation": "INTERNAL", "matter_id": "NOT-A-MATTER"}}],
    )
    assert bad_guarded["invalid_matter_id"] is True
    assert _eval_if_node("WF_03_Rev_Invoicer.json", "Valid Matter ID?", bad_guarded) is False


def test_stage03_draft_payload_literal_includes_matter_id() -> None:
    source = (REPO_ROOT / "backend" / "routes_stage02c_04.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    found = False
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "draft_payload"
            and isinstance(node.value, ast.Dict)
        ):
            keys = [k.value for k in node.value.keys if isinstance(k, ast.Constant)]
            if "matter_id" in keys and "subject" in keys and "body" in keys:
                found = True
                break
    assert found, "Expected draft_payload dict in backend/routes_stage02c_04.py to include 'matter_id'"
