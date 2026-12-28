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
        "/webhook/billing-checkout-portal",
        "/webhook/stripe-billing-webhook",
    ):
        assert path in content, f"Missing smoke-test coverage for {path}"


def test_webhook_smoke_suite_executes_all_12_endpoints_including_billing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import n8n_webhook_smoke_test as smoke  # noqa: E402

    seen_cf_headers: list[str] = []

    class _MockN8nHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            auth = self.headers.get("Authorization")
            if self.headers.get("Cf-Access-Jwt-Assertion"):
                seen_cf_headers.append(self.headers["Cf-Access-Jwt-Assertion"])

            if self.path == "/webhook/stripe-billing-webhook":
                self._send(401, {"ok": False, "error": "invalid_stripe_signature"})
                return

            if not auth:
                self._send(401, {"ok": False, "error": "unauthorized"})
                return

            if self.path == "/webhook/billing-checkout-portal":
                self._send(401, {"ok": False, "error": "invalid_billing_signature"})
                return

            if not body.get("tenant_id"):
                self._send(400, {"ok": False, "rejected": True, "error": "missing_tenant_id"})
                return

            if self.path == "/webhook/wf-00-intake":
                if body.get("matter_id") == "INVALID-MAT-123":
                    self._send(400, {"ok": False})
                else:
                    self._send(
                        200,
                        {
                            "isolation": "CLIENT-ISOLATED",
                            "allow_qdrant_768d": False,
                            "matter_id": body.get("matter_id"),
                        },
                    )
                return

            if self.path == "/webhook/wf-00b-fieldit-wo":
                if body.get("dispatch_date") == "2026-12-26":
                    self._send(400, {"status": "REJECTED_WEEKEND_DISPATCH", "avenue": "FieldIT"})
                else:
                    self._send(200, {"avenue": "FieldIT", "isolation": "CLIENT-ISOLATED"})
                return

            if self.path == "/webhook/spatialops-flightdeck-intake":
                if body.get("matter_id") == "BAD-MATTER-ID":
                    self._send(400, {"ok": False})
                else:
                    self._send(200, {"entity": "FieldIT", "isolation": "CLIENT-ISOLATED", "dry_run": True})
                return

            if self.path == "/webhook/flightdeck-doc-autodraft":
                self._send(400, {"ok": False})
                return

            if self.path == "/webhook/flightdeck-print-batch":
                if body.get("payload") == "{not-valid-json" or body.get("matter_id") == "INVALID-PRINT-ID":
                    self._send(400, {"ok": False})
                else:
                    self._send(200, {"ok": True})
                return

            if self.path == "/webhook/wf-02c-docs":
                if body.get("matter_id") == "NOT-A-MATTER":
                    self._send(400, {"ok": False})
                else:
                    self._send(
                        200,
                        {
                            "dry_run": True,
                            "isolation": "CLIENT-ISOLATED",
                            "qdrant_allowed": False,
                            "doc_engine": {"mcp_server": "http://host.docker.internal:8726"},
                        },
                    )
                return

            if self.path == "/webhook/wf-01-lock-gate":
                if body.get("matter_id") == "BAD-ID":
                    self._send(400, {"ok": False, "error": "invalid_matter_id"})
                else:
                    self._send(200, {"ok": True, "isolation": "CLIENT-ISOLATED", "qdrant_allowed": False})
                return

            if self.path in ("/webhook/wf-03-quote", "/webhook/wf-04-catalog"):
                self._send(400, {"ok": False})
                return

            if self.path == "/webhook/wf-05-audit":
                if body.get("matter_id") == "BAD-ID":
                    self._send(400, {"ok": False, "error": "invalid_matter_id"})
                else:
                    self._send(200, {"ok": True, "isolation": "CLIENT-ISOLATED"})
                return

            self._send(404, {"ok": False})

    monkeypatch.setenv("CF_ACCESS_JWT", "test-cf-jwt-assertion")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockN8nHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        total_checks, passed_endpoints, failures = smoke.run_smoke_suite(
            base_url=f"http://127.0.0.1:{port}",
            auth_token="Bearer test-smoke-token",
            timeout=5.0,
        )
        assert failures == []
        assert passed_endpoints == 12
        assert total_checks >= 31
        assert len(seen_cf_headers) == total_checks
    finally:
        server.shutdown()
        server.server_close()
