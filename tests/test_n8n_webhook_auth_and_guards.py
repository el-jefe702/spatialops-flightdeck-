"""Tests for n8n webhook header auth, Telegram allowlist, /reinject matterId guard, and Job ID path-traversal guards."""
from __future__ import annotations

import email.message
import importlib.util
import io
import json
import shutil
import subprocess
import urllib.error
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TELEGRAM_ROUTER_PATH = REPO_ROOT / "n8n" / "SpatialOps_FlightDeck_Telegram_Router.json"
INTAKE_COMPILER_PATH = REPO_ROOT / "n8n" / "Dynamic_Intake_Compiler.json"
ISOLATION_GUARD_PATH = REPO_ROOT / "n8n" / "WF_Common_Isolation_Guard.json"
AUTO_DRAFT_PATH = REPO_ROOT / "n8n" / "FlightDeck_Deterministic_Doc_Auto_Draft.json"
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


def _eval_n8n_expression(
    expr_raw: str,
    item: dict[str, Any],
    *,
    node_refs: dict[str, list[dict[str, Any]]] | None = None,
) -> Any:
    """Evaluate an n8n `={{ ... }}` expression in Node.js with `$json` and `$()` bound."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    raw = expr_raw.strip()
    if raw.startswith("={{") and raw.endswith("}}"):
        expr = raw[3:-2].strip()
    else:
        return raw
    payload = {"item": item, "nodeRefs": node_refs or {}}
    harness = (
        "const cfg = JSON.parse(process.argv[1]);\n"
        "const $json = cfg.item;\n"
        "const $ = (name) => ({\n"
        "  first: () => ((cfg.nodeRefs[name] || [])[0] ? { json: cfg.nodeRefs[name][0] } : undefined),\n"
        "  all: () => (cfg.nodeRefs[name] || []).map(j => ({ json: j })),\n"
        "});\n"
        "const fn = new Function('$json', '$', 'return (' + process.argv[2] + ');');\n"
        "process.stdout.write(JSON.stringify(fn($json, $)));\n"
    )
    proc = subprocess.run(
        [node_bin, "-e", harness, json.dumps(payload), expr],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_telegram_router_forwards_matter_id_for_catalog_audit_and_docs() -> None:
    wf = _load_json(TELEGRAM_ROUTER_PATH)
    parse_js = _get_node(wf, "Parse Command")["parameters"]["jsCode"]

    cases = [
        ("/catalog MAT-20261226-001", "HTTP /catalog", "MAT-20261226-001"),
        ("/audit MAT-20261226-002", "HTTP /audit", "MAT-20261226-002"),
        ("/docs MAT-20261226-003", "HTTP /docs", "MAT-20261226-003"),
    ]
    for text, node_name, expected_matter_id in cases:
        proc = _run_code_node(
            parse_js,
            [
                {
                    "message": {
                        "chat": {"id": AUTHORIZED_OPERATOR_ID},
                        "from": {"id": AUTHORIZED_OPERATOR_ID, "username": "operator"},
                        "text": text,
                    }
                }
            ],
        )
        assert proc.returncode == 0, proc.stderr
        [parsed_item] = json.loads(proc.stdout)
        assert parsed_item["matter_id"] == expected_matter_id
        assert parsed_item["matterId"] == expected_matter_id

        node = _get_node(wf, node_name)
        serialized_body = _eval_n8n_expression(node["parameters"]["jsonBody"], parsed_item)
        body = json.loads(serialized_body)
        assert body["matter_id"] == expected_matter_id
        assert body["tenant_id"] == "spatialops"
        assert body["source"] == "telegram"
        if node_name == "HTTP /docs":
            assert body["matterId"] == expected_matter_id
        if node_name == "HTTP /catalog":
            assert body["isolation"] == "CLIENT-ISOLATED"
            assert body["isolated"] is True
            assert body["qdrant_768d_indexing"] is False
            assert body["allow_qdrant_768d"] is False

    # No-argument /catalog and /audit emit empty matter_id so downstream workflows normalize cleanly
    for text, node_name in (("/catalog", "HTTP /catalog"), ("/audit", "HTTP /audit")):
        proc = _run_code_node(
            parse_js,
            [
                {
                    "message": {
                        "chat": {"id": AUTHORIZED_OPERATOR_ID},
                        "from": {"id": AUTHORIZED_OPERATOR_ID, "username": "operator"},
                        "text": text,
                    }
                }
            ],
        )
        assert proc.returncode == 0, proc.stderr
        [parsed_item] = json.loads(proc.stdout)
        node = _get_node(wf, node_name)
        body = json.loads(_eval_n8n_expression(node["parameters"]["jsonBody"], parsed_item))
        assert body["matter_id"] == ""


def test_telegram_router_post_nodes_set_json_content_type_and_header() -> None:
    wf = _load_json(TELEGRAM_ROUTER_PATH)
    expected_post_nodes = [
        "HTTP /intake",
        "HTTP /wo",
        "HTTP /lock",
        "HTTP /quote",
        "HTTP /docs",
        "HTTP /reinject",
        "HTTP /catalog",
        "HTTP /audit",
    ]
    for node_name in expected_post_nodes:
        node = _get_node(wf, node_name)
        params = node["parameters"]
        assert params["method"] == "POST", node_name
        assert params["specifyBody"] == "json", node_name
        assert params["contentType"] == "json", node_name
        assert params["sendHeaders"] is True, node_name
        headers = {
            str(h.get("name", "")).strip().lower(): str(h.get("value", "")).strip().lower()
            for h in (params.get("headerParameters") or {}).get("parameters") or []
            if isinstance(h, dict)
        }
        assert headers.get("content-type") == "application/json", node_name
        assert headers.get("accept") == "application/json", node_name


def test_check_n8n_drift_detects_telegram_router_matter_id_and_json_content_type_regressions(
    tmp_path: Path,
) -> None:
    spec = importlib.util.spec_from_file_location(
        "check_n8n_drift_mod",
        REPO_ROOT / "scripts" / "check_n8n_drift.py",
    )
    assert spec is not None and spec.loader is not None
    drift_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(drift_mod)

    # Real repo n8n/ directory must pass cleanly
    assert drift_mod.check_n8n_directory(REPO_ROOT / "n8n") == []

    # Copy n8n/ to a temp directory and inject regressions into Telegram Router only
    temp_n8n = tmp_path / "n8n"
    shutil.copytree(REPO_ROOT / "n8n", temp_n8n)
    router_copy = temp_n8n / "SpatialOps_FlightDeck_Telegram_Router.json"
    wf = json.loads(router_copy.read_text(encoding="utf-8"))

    # 1. Drop matter_id from HTTP /catalog and HTTP /audit
    for node_name in ("HTTP /catalog", "HTTP /audit"):
        node = _get_node(wf, node_name)
        node["parameters"]["jsonBody"] = node["parameters"]["jsonBody"].replace(
            "matter_id: $json.matter_id || $json.matterId, ", ""
        )

    # 2. Drop contentType from HTTP /docs
    docs_node = _get_node(wf, "HTTP /docs")
    docs_node["parameters"].pop("contentType", None)

    # 3. Drop Content-Type header from HTTP /intake
    intake_node = _get_node(wf, "HTTP /intake")
    intake_node["parameters"]["headerParameters"]["parameters"] = [
        h
        for h in intake_node["parameters"]["headerParameters"]["parameters"]
        if str(h.get("name", "")).strip().lower() != "content-type"
    ]

    router_copy.write_text(json.dumps(wf, indent=2) + "\n", encoding="utf-8")

    findings = drift_mod.check_n8n_directory(temp_n8n)
    by_rule = {(f["rule"], f["source"]): f["message"] for f in findings}
    matter_findings = [f for f in findings if f["rule"] == "telegram-router-missing-matter-id"]
    assert len(matter_findings) == 2
    assert any("HTTP /catalog" in f["message"] for f in matter_findings)
    assert any("HTTP /audit" in f["message"] for f in matter_findings)
    assert ("telegram-router-missing-json-content-type", "SpatialOps_FlightDeck_Telegram_Router.json") in by_rule
    assert "HTTP /docs" in by_rule[
        ("telegram-router-missing-json-content-type", "SpatialOps_FlightDeck_Telegram_Router.json")
    ]
    assert ("telegram-router-missing-content-type-header", "SpatialOps_FlightDeck_Telegram_Router.json") in by_rule
    assert "HTTP /intake" in by_rule[
        ("telegram-router-missing-content-type-header", "SpatialOps_FlightDeck_Telegram_Router.json")
    ]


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
    guard_wf = _load_json(ISOLATION_GUARD_PATH)
    norm_js = _get_node(wf, "Normalize Tier 1 Isolation")["parameters"]["jsCode"]
    guard_js = _get_node(guard_wf, "Normalize & Enforce Fail-Closed Isolation")["parameters"]["jsCode"]
    merge_js = _get_node(wf, "Merge Intake JSON")["parameters"]["jsCode"]
    assert "INTERNAL_TENANT_IDS" not in merge_js
    assert "Invoke Isolation Guard" in merge_js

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

    proc_guard = _run_code_node(guard_js, norm_items)
    assert proc_guard.returncode == 0, proc_guard.stderr
    guard_items = json.loads(proc_guard.stdout)

    proc = _run_code_node(
        merge_js,
        [{"tier2_field": "ok"}],
        node_refs={
            "Page 1 - Tier 1 Baseline": [tier1],
            "Invoke Isolation Guard": guard_items,
        },
    )
    assert proc.returncode == 0, proc.stderr
    [out] = json.loads(proc.stdout)
    assert out["tenant_id"] == "spatialops"
    assert out["is_external_tenant"] is False
    assert out["job_id"] == "MAT-20261226-001"
    assert out["compiled_pdf"] == "/data/compiled/spatialops/MAT-20261226-001.pdf"

    # Without Invoke Isolation Guard output, Merge Intake JSON fails closed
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
        "/webhook/spatialops-flightdeck-assistant",
        "/webhook/flightdeck-colab-url",
        "/webhook/flightdeck-colab-url-get",
    ):
        assert path in content, f"Missing smoke-test coverage for {path}"
    mod = _load_smoke_module()
    assert len(mod.SMOKE_TEST_WEBHOOK_PATHS) == 15


def test_webhook_smoke_suite_executes_all_15_endpoints_including_billing(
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
    colab_mutations: list[dict[str, Any]] = []
    assistant_llm_calls: list[dict[str, Any]] = []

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

        def do_GET(self) -> None:
            auth = self.headers.get("Authorization")
            if self.headers.get("Cf-Access-Jwt-Assertion"):
                seen_cf_headers.append(self.headers["Cf-Access-Jwt-Assertion"])

            if self.path == "/webhook/flightdeck-colab-url-get":
                if not auth:
                    self._send(401, {"ok": False, "error": "unauthorized"})
                    return
                self._send(200, {"url": "https://demo-colab.trycloudflare.com"})
                return

            self._send(404, {"ok": False})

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

            if self.path == "/webhook/flightdeck-colab-url":
                if body.get("service") != "flightdeck-cad":
                    self._send(400, {"error": "service must be flightdeck-cad"})
                    return
                url_val = str(body.get("url") or "").strip().rstrip("/")
                if not url_val.startswith("https://") or not url_val.endswith(".trycloudflare.com"):
                    self._send(400, {"error": "A valid https://*.trycloudflare.com url is required"})
                    return
                colab_mutations.append(body)
                self._send(200, {"status": "stored", "url": url_val})
                return

            if not body.get("tenant_id"):
                self._send(400, {"ok": False, "rejected": True, "error": "missing_tenant_id"})
                return

            if self.path == "/webhook/spatialops-flightdeck-assistant":
                matter_id = str(body.get("matter_id") or "").strip()
                session_id = str(body.get("sessionId") or "").strip()
                if not matter_id and not session_id:
                    self._send(400, {"ok": False, "error": "missing_identifier"})
                    return
                assistant_llm_calls.append(body)
                self._send(200, {"ok": True})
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
                matter_id = str(body.get("matter_id") or "").strip()
                if not smoke.CANONICAL_MATTER_ID_RE.fullmatch(matter_id):
                    self._send(400, {"ok": False, "error": "invalid_matter_id"})
                else:
                    kind = str(body.get("kind") or "all").strip().lower()
                    if kind not in ("spec", "bom", "cad", "all"):
                        kind = "all"
                    self._send(
                        200,
                        {
                            "status": "DRAFTED_AWAITING_HUMAN_GATE",
                            "matter_id": matter_id,
                            "doc_type": str(body.get("doc_type") or kind),
                            "kind": kind,
                            "source": str(body.get("source") or "n8n-autodraft"),
                            "gate": str(body.get("gate") or "PRE_BUILD_HUMAN_GATE"),
                            "isolation": "CLIENT-ISOLATED",
                            "generated": [f"{matter_id}_Spec_revA.md"],
                            "files": [{"name": f"{matter_id}_Spec_revA.md", "size": 1024}],
                            "state": {"matter_id": matter_id, "gates": {"02": "FILES_PRODUCED"}},
                            "cad_archetype": None,
                        },
                    )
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
        assert passed_endpoints == 15
        assert total_checks >= 39
        assert len(seen_cf_headers) == total_checks
        assert colab_mutations == []
        assert assistant_llm_calls == []
    finally:
        server.shutdown()
        server.server_close()


def _load_smoke_module() -> Any:
    spec = importlib.util.spec_from_file_location("n8n_webhook_smoke_test", SMOKE_TEST_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_headers(mapping: dict[str, str]) -> email.message.Message:
    msg = email.message.Message()
    for key, value in mapping.items():
        msg[key] = value
    return msg


class _FakeHTTPResponse:
    def __init__(
        self,
        status: int,
        body: bytes,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status = status
        self._body = body
        self.headers = _make_headers(headers or {})

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


def _make_http_error(
    url: str,
    code: int,
    msg: str,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url=url,
        code=code,
        msg=msg,
        hdrs=_make_headers(headers or {}),
        fp=io.BytesIO(body),
    )


def test_no_redirect_handler_disables_automatic_redirects() -> None:
    mod = _load_smoke_module()
    handler = mod._NoRedirectHandler()
    req = mod.urllib.request.Request("https://n8n.spatialops.llc/webhook/wf-00-intake")
    result = handler.redirect_request(
        req,
        io.BytesIO(b""),
        302,
        "Found",
        _make_headers({"Location": "https://spatialops.cloudflareaccess.com/cdn-cgi/access/login"}),
        "https://spatialops.cloudflareaccess.com/cdn-cgi/access/login",
    )
    assert result is None


def test_send_probe_detects_302_cloudflare_access_redirect_without_following(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_smoke_module()
    captured_requests: list[Any] = []
    login_url = "https://spatialops.cloudflareaccess.com/cdn-cgi/access/login/n8n.spatialops.llc"

    class _FakeOpener:
        def open(self, req: Any, timeout: float = 20.0) -> Any:
            captured_requests.append(req)
            raise _make_http_error(
                req.full_url,
                302,
                "Found",
                body=b"",
                headers={"Location": login_url, "Content-Type": "text/html"},
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *handlers: _FakeOpener())

    res = mod.send_probe(
        "https://n8n.spatialops.llc",
        "/webhook/wf-00-intake",
        body_bytes=b'{"summary":"probe"}',
        auth_token="Bearer test-token",
    )
    assert len(captured_requests) == 1
    assert res.status == 302
    assert res.parsed is None
    assert res.diagnostic is not None
    assert "302" in res.diagnostic
    assert "Cloudflare Access" in res.diagnostic
    assert "spatialops.cloudflareaccess.com" in res.diagnostic
    assert login_url in res.diagnostic


@pytest.mark.parametrize("status_code", [301, 303, 307, 308])
def test_send_probe_reports_non_access_redirects(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    mod = _load_smoke_module()
    target = "https://edge.example.test/moved"

    class _FakeOpener:
        def open(self, req: Any, timeout: float = 20.0) -> Any:
            raise _make_http_error(
                req.full_url,
                status_code,
                "Redirect",
                headers={"Location": target},
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *handlers: _FakeOpener())

    res = mod.send_probe(
        "https://n8n.spatialops.llc",
        "/webhook/wf-00-intake",
        body_bytes=b"{}",
    )
    assert res.status == status_code
    assert res.diagnostic is not None
    assert str(status_code) in res.diagnostic
    assert target in res.diagnostic
    assert "edge.example.test" in res.diagnostic


@pytest.mark.parametrize("status_code", [502, 503, 504])
def test_send_probe_reports_origin_5xx_errors(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    mod = _load_smoke_module()

    class _FakeOpener:
        def open(self, req: Any, timeout: float = 20.0) -> Any:
            raise _make_http_error(
                req.full_url,
                status_code,
                "Bad Gateway",
                body=b"error code: 502",
                headers={
                    "server": "cloudflare",
                    "cf-ray": "a7062a15185cd836-ORD",
                    "Content-Type": "text/plain; charset=UTF-8",
                },
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *handlers: _FakeOpener())

    res = mod.send_probe(
        "https://n8n.spatialops.llc",
        "/mcp-server/http",
        body_bytes=None,
        method="GET",
        expect_json=False,
    )
    assert res.status == status_code
    assert res.diagnostic is not None
    assert str(status_code) in res.diagnostic
    assert "Origin/gateway error" in res.diagnostic
    assert "server=cloudflare" in res.diagnostic
    assert "cf-ray=a7062a15185cd836-ORD" in res.diagnostic


def test_send_probe_flags_unexpected_html_on_json_webhook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_smoke_module()

    class _FakeOpener:
        def open(self, req: Any, timeout: float = 20.0) -> Any:
            return _FakeHTTPResponse(
                200,
                b"<html><body>Cloudflare Access Sign In</body></html>",
                headers={"Content-Type": "text/html; charset=utf-8"},
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *handlers: _FakeOpener())

    res = mod.send_probe(
        "https://n8n.spatialops.llc",
        "/webhook/wf-00-intake",
        body_bytes=b"{}",
        expect_json=True,
    )
    assert res.status == 200
    assert res.parsed is None
    assert res.diagnostic is not None
    assert "text/html" in res.diagnostic


def test_send_probe_preserves_cloudflare_access_and_auth_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_smoke_module()
    captured: list[Any] = []

    class _FakeOpener:
        def open(self, req: Any, timeout: float = 20.0) -> Any:
            captured.append(req)
            return _FakeHTTPResponse(
                200,
                b'{"ok": true}',
                headers={"Content-Type": "application/json"},
            )

    monkeypatch.setenv("CF_ACCESS_JWT", "jwt-sample-value")
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "cid-sample")
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "csec-sample")
    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *handlers: _FakeOpener())

    res = mod.send_probe(
        "https://n8n.spatialops.llc",
        "/webhook/wf-05-audit",
        body_bytes=b'{"matter_id":"MAT-20261225-010"}',
        auth_token="Bearer fd-token",
    )
    assert res.status == 200
    assert res.parsed == {"ok": True}
    assert res.diagnostic is None
    headers = {k.lower(): v for k, v in captured[0].header_items()}
    assert headers["cf-access-jwt-assertion"] == "jwt-sample-value"
    assert headers["cf-access-client-id"] == "cid-sample"
    assert headers["cf-access-client-secret"] == "csec-sample"
    assert headers["authorization"] == "Bearer fd-token"


def test_check_origin_cli_exits_zero_when_healthy_without_auth_token(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_smoke_module()
    for env_key in ("N8N_WEBHOOK_AUTH_TOKEN", "N8N_HEADER_AUTH_VALUE", "FLIGHTDECK_API_TOKEN"):
        monkeypatch.delenv(env_key, raising=False)

    class _HealthyOpener:
        def open(self, req: Any, timeout: float = 20.0) -> Any:
            if req.full_url.endswith("/mcp-server/http"):
                raise _make_http_error(
                    req.full_url,
                    405,
                    "Method Not Allowed",
                    body=b'{"error":"method not allowed"}',
                    headers={"Content-Type": "application/json"},
                )
            if req.full_url.endswith("/healthz"):
                return _FakeHTTPResponse(
                    200,
                    b'{"status":"ok"}',
                    headers={"Content-Type": "application/json"},
                )
            if req.full_url.endswith("/webhook/nonexistent-probe-readonly"):
                raise _make_http_error(
                    req.full_url,
                    404,
                    "Not Found",
                    body=b'{"code":404,"message":"not registered"}',
                    headers={"Content-Type": "application/json"},
                )
            raise AssertionError(f"Unexpected URL probed: {req.full_url}")

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *handlers: _HealthyOpener())

    rc = mod.main(["--check-origin", "--base-url", "https://n8n.spatialops.llc"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "N8N ORIGIN PRE-FLIGHT PASSED" in out
    assert "[PASS] Pre-flight GET /mcp-server/http" in out
    assert "[PASS] Pre-flight GET /healthz" in out
    assert "[PASS] Pre-flight GET /webhook/nonexistent-probe-readonly" in out


def test_check_origin_cli_exits_nonzero_on_502_origin_and_302_access_redirect(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_smoke_module()
    login_url = "https://spatialops.cloudflareaccess.com/cdn-cgi/access/login/n8n.spatialops.llc"

    class _OutageOpener:
        def open(self, req: Any, timeout: float = 20.0) -> Any:
            if req.full_url.endswith("/mcp-server/http"):
                raise _make_http_error(
                    req.full_url,
                    502,
                    "Bad Gateway",
                    body=b"error code: 502",
                    headers={"server": "cloudflare", "cf-ray": "a7062a15185cd836-ORD"},
                )
            if req.full_url.endswith("/healthz"):
                raise _make_http_error(
                    req.full_url,
                    302,
                    "Found",
                    body=b"",
                    headers={"Location": login_url},
                )
            if req.full_url.endswith("/webhook/nonexistent-probe-readonly"):
                raise _make_http_error(
                    req.full_url,
                    302,
                    "Found",
                    body=b"",
                    headers={"Location": login_url},
                )
            raise AssertionError(f"Unexpected URL probed: {req.full_url}")

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *handlers: _OutageOpener())

    rc = mod.main(["--check-origin", "--base-url", "https://n8n.spatialops.llc"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "N8N ORIGIN PRE-FLIGHT FAILED" in out
    assert "Origin/gateway error (HTTP 502)" in out
    assert "[FAIL] Pre-flight GET /healthz" in out
    assert "Cloudflare Access redirect (HTTP 302)" in out
    assert "spatialops.cloudflareaccess.com" in out


@pytest.mark.parametrize("healthz_status", [302, 502])
def test_check_origin_fails_when_healthz_fails_alone(
    monkeypatch: pytest.MonkeyPatch,
    healthz_status: int,
) -> None:
    mod = _load_smoke_module()
    login_url = "https://spatialops.cloudflareaccess.com/cdn-cgi/access/login/n8n.spatialops.llc"

    class _HealthzOnlyFailureOpener:
        def open(self, req: Any, timeout: float = 20.0) -> Any:
            if req.full_url.endswith("/mcp-server/http"):
                raise _make_http_error(
                    req.full_url,
                    405,
                    "Method Not Allowed",
                    body=b'{"error":"method not allowed"}',
                    headers={"Content-Type": "application/json"},
                )
            if req.full_url.endswith("/healthz"):
                if healthz_status == 302:
                    raise _make_http_error(
                        req.full_url,
                        302,
                        "Found",
                        headers={"Location": login_url},
                    )
                raise _make_http_error(
                    req.full_url,
                    502,
                    "Bad Gateway",
                    body=b"error code: 502",
                    headers={"server": "cloudflare", "cf-ray": "a70f31bc5b183215-ORD"},
                )
            if req.full_url.endswith("/webhook/nonexistent-probe-readonly"):
                raise _make_http_error(
                    req.full_url,
                    404,
                    "Not Found",
                    body=b'{"code":404}',
                    headers={"Content-Type": "application/json"},
                )
            raise AssertionError(f"Unexpected URL probed: {req.full_url}")

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *handlers: _HealthzOnlyFailureOpener())

    ok, failures = mod.check_origin("https://n8n.spatialops.llc", timeout=5.0)
    assert ok is False
    assert len(failures) == 1
    assert "/healthz" in failures[0]
    assert f"status={healthz_status}" in failures[0]


def test_http_302_diagnostic_distinguishes_missing_env_vars_from_rejected_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_smoke_module()
    login_url = "https://spatialops.cloudflareaccess.com/cdn-cgi/access/login/n8n.spatialops.llc"

    class _Access302Opener:
        def open(self, req: Any, timeout: float = 20.0) -> Any:
            raise _make_http_error(
                req.full_url,
                302,
                "Found",
                headers={"Location": login_url},
            )

    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *handlers: _Access302Opener())

    # 1. Both CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET missing (and no CF_ACCESS_JWT)
    for key in ("CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET", "CF_ACCESS_JWT"):
        monkeypatch.delenv(key, raising=False)
    res_missing = mod.send_probe(
        "https://n8n.spatialops.llc",
        "/healthz",
        method="GET",
        expect_json=True,
    )
    assert res_missing.status == 302
    assert res_missing.diagnostic is not None
    assert "missing local CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET" in res_missing.diagnostic
    assert "rejected by Cloudflare Access policy" not in res_missing.diagnostic

    # 2. Only CF_ACCESS_CLIENT_ID set (missing CF_ACCESS_CLIENT_SECRET)
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "cid-only-value")
    monkeypatch.delenv("CF_ACCESS_CLIENT_SECRET", raising=False)
    res_missing_secret = mod.send_probe(
        "https://n8n.spatialops.llc",
        "/webhook/nonexistent-probe-readonly",
        method="GET",
        expect_json=True,
    )
    assert res_missing_secret.diagnostic is not None
    assert "missing local CF_ACCESS_CLIENT_SECRET" in res_missing_secret.diagnostic
    assert "cid-only-value" not in res_missing_secret.diagnostic

    # 3. Only CF_ACCESS_CLIENT_SECRET set (missing CF_ACCESS_CLIENT_ID)
    monkeypatch.delenv("CF_ACCESS_CLIENT_ID", raising=False)
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "csec-only-secret")
    res_missing_id = mod.send_probe(
        "https://n8n.spatialops.llc",
        "/webhook/nonexistent-probe-readonly",
        method="GET",
        expect_json=True,
    )
    assert res_missing_id.diagnostic is not None
    assert "missing local CF_ACCESS_CLIENT_ID" in res_missing_id.diagnostic
    assert "csec-only-secret" not in res_missing_id.diagnostic

    # 4. Both CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET set -> rejected by Access policy
    monkeypatch.setenv("CF_ACCESS_CLIENT_ID", "cid-sent-value")
    monkeypatch.setenv("CF_ACCESS_CLIENT_SECRET", "csec-sent-secret")
    res_rejected = mod.send_probe(
        "https://n8n.spatialops.llc",
        "/healthz",
        method="GET",
        expect_json=True,
    )
    assert res_rejected.diagnostic is not None
    assert "CF_ACCESS_CLIENT_ID/CF_ACCESS_CLIENT_SECRET" in res_rejected.diagnostic
    assert "rejected by Cloudflare Access policy" in res_rejected.diagnostic
    assert "cid-sent-value" not in res_rejected.diagnostic
    assert "csec-sent-secret" not in res_rejected.diagnostic

    # 5. CF_ACCESS_JWT set alone -> rejected by Access policy (without leaking JWT)
    monkeypatch.delenv("CF_ACCESS_CLIENT_ID", raising=False)
    monkeypatch.delenv("CF_ACCESS_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("CF_ACCESS_JWT", "super-secret-jwt-value")
    res_jwt_rejected = mod.send_probe(
        "https://n8n.spatialops.llc",
        "/healthz",
        method="GET",
        expect_json=True,
    )
    assert res_jwt_rejected.diagnostic is not None
    assert "CF_ACCESS_JWT" in res_jwt_rejected.diagnostic
    assert "rejected by Cloudflare Access policy" in res_jwt_rejected.diagnostic
    assert "super-secret-jwt-value" not in res_jwt_rejected.diagnostic


def test_server726_recover_n8n_tunnel_script_and_runbook(tmp_path: Path) -> None:
    import os
    import stat
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    recover_script = REPO_ROOT / "deploy" / "server726-recover-n8n-tunnel.sh"
    runbook_path = REPO_ROOT / "docs" / "N8N_TUNNEL_ACCESS_RUNBOOK.md"

    assert recover_script.is_file()
    assert runbook_path.is_file()
    subprocess.run(["bash", "-n", str(recover_script)], check=True)

    runbook_text = runbook_path.read_text(encoding="utf-8")
    for required_token in (
        "/webhook/*",
        "/healthz",
        "/mcp-server/http",
        "CF_ACCESS_CLIENT_ID",
        "CF_ACCESS_CLIENT_SECRET",
        "/webhook/stripe-billing-webhook",
        "Service Auth",
        "WEBHOOK_URL=https://n8n.spatialops.llc",
        "15/15 endpoints passed",
        "sync_n8n_workflows.py",
        "cPxWZBdZHekJDIgL",
        "--live-url",
    ):
        assert required_token in runbook_text, f"Runbook missing required topic: {required_token}"

    # Spin up a local mock n8n /healthz server that fails until a flag file exists
    healthy_flag = tmp_path / "n8n_healthy"
    tunnel_running_flag = tmp_path / "tunnel_running"

    class _HealthzHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/healthz" and healthy_flag.exists():
                body = b'{"status":"ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(503)
                self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _HealthzHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        docker_log = tmp_path / "docker.log"
        fake_docker = bin_dir / "docker"
        fake_docker.write_text(
            "#!/usr/bin/env bash\n"
            f'echo "$*" >> "{docker_log}"\n'
            'if [[ "$1" == "inspect" ]]; then\n'
            '  if [[ "$*" == *"{{.State.Running}}"* ]]; then\n'
            '    if [[ "$*" == *"spatialops-flightdeck-tunnel"* ]]; then\n'
            f'      [[ -f "{tunnel_running_flag}" ]] && echo "true" || echo "false"\n'
            '      exit 0\n'
            '    fi\n'
            '    echo "true"\n'
            '    exit 0\n'
            '  fi\n'
            '  if [[ "$*" == *"{{if .State.Health}}"* ]]; then\n'
            '    exit 0\n'
            '  fi\n'
            '  exit 0\n'
            'fi\n'
            'if [[ "$1" == "restart" ]]; then\n'
            '  if [[ "$2" == "n8n" ]]; then\n'
            f'    touch "{healthy_flag}"\n'
            '  elif [[ "$2" == "spatialops-flightdeck-tunnel" ]]; then\n'
            f'    touch "{tunnel_running_flag}"\n'
            '  fi\n'
            '  exit 0\n'
            'fi\n'
            'if [[ "$1" == "logs" ]]; then\n'
            '  echo "INF Registered tunnel connection connIndex=0"\n'
            '  exit 0\n'
            'fi\n'
            'exit 0\n',
            encoding="utf-8",
        )
        fake_docker.chmod(fake_docker.stat().st_mode | stat.S_IXUSR)

        app_dir = tmp_path / "app"
        app_dir.mkdir()
        (app_dir / ".env").write_text(
            "CF_ACCESS_CLIENT_SECRET=do-not-leak-secret-999\n"
            "CLOUDFLARE_TUNNEL_TOKEN=do-not-leak-tunnel-888\n",
            encoding="utf-8",
        )

        env = os.environ.copy()
        env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
        env["N8N_LOCAL_URL"] = f"http://127.0.0.1:{port}"
        env["HEALTH_TIMEOUT_SECONDS"] = "5"
        env["HEALTH_INTERVAL_SECONDS"] = "1"
        env["SKIP_EXTERNAL_PREFLIGHT"] = "true"

        # 1. --check-only fails when unhealthy and does not restart anything
        res_check = subprocess.run(
            ["bash", str(recover_script), "--check-only", str(app_dir)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_check.returncode == 1
        assert not healthy_flag.exists()
        assert not tunnel_running_flag.exists()

        # 2. Recovery mode restarts both n8n and cloudflared and succeeds
        res_recover = subprocess.run(
            ["bash", str(recover_script), str(app_dir)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_recover.returncode == 0, res_recover.stderr
        assert healthy_flag.exists()
        assert tunnel_running_flag.exists()
        docker_calls = docker_log.read_text(encoding="utf-8")
        assert "restart n8n" in docker_calls
        assert "restart spatialops-flightdeck-tunnel" in docker_calls
        assert "do-not-leak-secret-999" not in res_recover.stdout + res_recover.stderr
        assert "do-not-leak-tunnel-888" not in res_recover.stdout + res_recover.stderr

        # 3. Subsequent --check-only passes when both services are healthy
        res_check_ok = subprocess.run(
            ["bash", str(recover_script), "--check-only", str(app_dir)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_check_ok.returncode == 0, res_check_ok.stderr
    finally:
        server.shutdown()
        server.server_close()


def test_full_suite_aborts_on_preflight_failure_unless_skipped(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_smoke_module()
    monkeypatch.setenv("N8N_WEBHOOK_AUTH_TOKEN", "Bearer test-token")

    suite_called = False

    def _fake_run_smoke_suite(**kwargs: Any) -> tuple[int, int, list[str]]:
        nonlocal suite_called
        suite_called = True
        return 39, 15, []

    monkeypatch.setattr(mod, "run_smoke_suite", _fake_run_smoke_suite)
    monkeypatch.setattr(
        mod,
        "check_origin",
        lambda base_url, timeout=20.0: (False, ["Pre-flight GET /mcp-server/http (status=502)"]),
    )

    rc_abort = mod.main(["--base-url", "https://n8n.spatialops.llc"])
    out_abort = capsys.readouterr().out
    assert rc_abort == 1
    assert suite_called is False
    assert "aborting 15-endpoint smoke suite" in out_abort

    rc_skip = mod.main(["--skip-preflight", "--base-url", "https://n8n.spatialops.llc"])
    out_skip = capsys.readouterr().out
    assert rc_skip == 0
    assert suite_called is True
    assert "N8N WEBHOOK SMOKE TEST PASSED: 15/15 endpoints passed" in out_skip


def test_check_origin_flags_legacy_defiantfungi_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_smoke_module()

    monkeypatch.setattr(
        mod,
        "send_probe",
        lambda base_url, path, **kwargs: mod.ProbeResult(200, '{"status":"ok"}', {"status": "ok"}, None),
    )
    ok_legacy_url, failures_legacy_url = mod.check_origin("https://n8n.defiantfungi.com")
    assert ok_legacy_url is False
    assert any("n8n.defiantfungi.com" in f and "n8n.spatialops.llc" in f for f in failures_legacy_url)

    monkeypatch.setattr(
        mod,
        "send_probe",
        lambda base_url, path, **kwargs: mod.ProbeResult(
            200,
            '{"webhookUrl":"https://n8n.defiantfungi.com/webhook/wf-00-intake"}',
            {"webhookUrl": "https://n8n.defiantfungi.com/webhook/wf-00-intake"},
            None,
        ),
    )
    ok_legacy_body, failures_legacy_body = mod.check_origin("https://n8n.spatialops.llc")
    assert ok_legacy_body is False
    assert any("n8n.defiantfungi.com" in f for f in failures_legacy_body)


def test_server726_recover_n8n_tunnel_webhook_url_verification(tmp_path: Path) -> None:
    import os
    import stat
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    recover_script = REPO_ROOT / "deploy" / "server726-recover-n8n-tunnel.sh"
    webhook_env_file = tmp_path / "n8n_container_env"

    class _HealthyHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _HealthyHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        fake_docker = bin_dir / "docker"
        fake_docker.write_text(
            "#!/usr/bin/env bash\n"
            'if [[ "$1" == "inspect" ]]; then\n'
            '  if [[ "$*" == *"{{.State.Running}}"* ]]; then\n'
            '    echo "true"\n'
            '    exit 0\n'
            '  fi\n'
            '  if [[ "$*" == *"{{range .Config.Env}}"* ]]; then\n'
            f'    [[ -f "{webhook_env_file}" ]] && cat "{webhook_env_file}"\n'
            '    exit 0\n'
            '  fi\n'
            '  exit 0\n'
            'fi\n'
            'if [[ "$1" == "logs" ]]; then\n'
            '  echo "INF Registered tunnel connection connIndex=0"\n'
            '  exit 0\n'
            'fi\n'
            'exit 0\n',
            encoding="utf-8",
        )
        fake_docker.chmod(fake_docker.stat().st_mode | stat.S_IXUSR)

        app_dir = tmp_path / "app"
        app_dir.mkdir()

        env = os.environ.copy()
        env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
        env["N8N_LOCAL_URL"] = f"http://127.0.0.1:{port}"
        env["SKIP_EXTERNAL_PREFLIGHT"] = "true"

        # 1. Legacy n8n.defiantfungi.com WEBHOOK_URL fails and never prints secrets
        webhook_env_file.write_text(
            "N8N_ENCRYPTION_KEY=super-secret-n8n-key-999\n"
            "WEBHOOK_URL=https://n8n.defiantfungi.com\n",
            encoding="utf-8",
        )
        res_legacy = subprocess.run(
            ["bash", str(recover_script), "--check-only", str(app_dir)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_legacy.returncode != 0
        combined_legacy = res_legacy.stdout + res_legacy.stderr
        assert "n8n.defiantfungi.com" in combined_legacy
        assert "N8N_TUNNEL_ACCESS_RUNBOOK.md" in combined_legacy
        assert "super-secret-n8n-key-999" not in combined_legacy

        # 2. Missing WEBHOOK_URL fails when --check-webhook-url is explicitly requested
        webhook_env_file.write_text("N8N_ENCRYPTION_KEY=super-secret-n8n-key-999\n", encoding="utf-8")
        res_missing = subprocess.run(
            ["bash", str(recover_script), "--check-only", "--check-webhook-url", str(app_dir)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_missing.returncode != 0
        assert "super-secret-n8n-key-999" not in res_missing.stdout + res_missing.stderr

        # 3. Canonical https://n8n.spatialops.llc passes with --check-webhook-url and leaks no secrets
        webhook_env_file.write_text(
            "N8N_ENCRYPTION_KEY=super-secret-n8n-key-999\n"
            "WEBHOOK_URL=https://n8n.spatialops.llc/\n",
            encoding="utf-8",
        )
        res_ok = subprocess.run(
            ["bash", str(recover_script), "--check-only", "--check-webhook-url", str(app_dir)],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res_ok.returncode == 0, res_ok.stderr
        combined_ok = res_ok.stdout + res_ok.stderr
        assert "https://n8n.spatialops.llc" in combined_ok
        assert "super-secret-n8n-key-999" not in combined_ok
    finally:
        server.shutdown()
        server.server_close()


def test_autodraft_workflow_aligns_with_stage02_contract_and_preserves_output() -> None:
    wf = _load_json(AUTO_DRAFT_PATH)
    assert wf["id"] == "1LbsHxu3AJD1pK66"
    assert wf["settings"]["errorWorkflow"] == EXPECTED_ERROR_WORKFLOW_ID

    # 1. Verify wiring: Has Matter ID? -> Validate Draft Gate & Payload -> Draft Strict JSON -> Respond Drafted (200) / 502
    has_matter_outputs = wf["connections"]["Has Matter ID?"]["main"]
    assert [edge["node"] for edge in has_matter_outputs[0]] == ["Validate Draft Gate & Payload"]
    assert [edge["node"] for edge in has_matter_outputs[1]] == ["Respond Missing Matter ID (400)"]

    validate_outputs = wf["connections"]["Validate Draft Gate & Payload"]["main"]
    assert [edge["node"] for edge in validate_outputs[0]] == ["Draft Strict JSON (FlightDeck + Ollama)"]

    draft_outputs = wf["connections"]["Draft Strict JSON (FlightDeck + Ollama)"]["main"]
    assert [edge["node"] for edge in draft_outputs[0]] == ["Respond Drafted (200)"]
    assert [edge["node"] for edge in draft_outputs[1]] == ["Respond Upstream Error (502)"]

    # 2. Verify Draft Strict JSON (FlightDeck + Ollama) timeout, onError, retryOnFail, and headers
    draft_node = _get_node(wf, "Draft Strict JSON (FlightDeck + Ollama)")
    assert draft_node["retryOnFail"] is False
    assert draft_node["onError"] == "continueErrorOutput"
    assert draft_node["parameters"]["options"]["timeout"] >= 30000
    assert draft_node["parameters"]["options"]["timeout"] == 45000
    headers = {
        h["name"]: h["value"]
        for h in draft_node["parameters"]["headerParameters"]["parameters"]
    }
    assert headers["X-Tenant-Id"] == "={{ $json.tenant_id }}"
    assert "kind" in draft_node["parameters"]["jsonBody"]

    # 3. Verify Validate Draft Gate & Payload Code node behavior across doc_type/kind/optional fields
    validate_node = _get_node(wf, "Validate Draft Gate & Payload")
    validate_js = validate_node["parameters"]["jsCode"]
    assert "process.env" not in validate_js

    guard_internal = {
        "tenant_id": "spatialops",
        "isolation": "INTERNAL",
        "isolated": False,
        "is_external_tenant": False,
        "isolation_guard_applied": True,
        "internal_connectors_allowed": True,
        "allow_qdrant_768d": True,
        "qdrant_768d_indexing": True,
    }

    cases = [
        # (input_overrides, expected_kind, expected_doc_type)
        ({"matter_id": "mat-20261230-001", "doc_type": "spec"}, "spec", "spec"),
        ({"matter_id": "MAT-20261230-002", "doc_type": "invoice"}, "bom", "invoice"),
        ({"matter_id": "MAT-20261230-003", "doc_type": "cad", "cad_archetype": "vertical_stand", "cad_params": {"dim_base_d": 140}, "tenant_slug": "acme-wl"}, "cad", "cad"),
        ({"matter_id": "MAT-20261230-004", "doc_type": "invoice", "kind": "spec"}, "spec", "invoice"),
        ({"matter_id": "MAT-20261230-005", "doc_type": "mystery_type"}, "all", "mystery_type"),
        ({"matter_id": "MAT-20261230-006"}, "all", "all"),
    ]
    for overrides, expected_kind, expected_doc_type in cases:
        item = {**guard_internal, **overrides}
        proc = _run_code_node(
            validate_js,
            [item],
            node_refs={"Invoke Isolation Guard": [guard_internal]},
        )
        assert proc.returncode == 0, proc.stderr
        [validated] = json.loads(proc.stdout)
        assert validated["matter_id"] == overrides["matter_id"].upper()
        assert validated["tenant_id"] == "spatialops"
        assert validated["kind"] == expected_kind
        assert validated["doc_type"] == expected_doc_type
        assert validated["isolation"] == "INTERNAL"

        # Evaluate Draft Strict JSON jsonBody expression
        serialized_req = _eval_n8n_expression(draft_node["parameters"]["jsonBody"], validated)
        req_body = json.loads(serialized_req)
        assert req_body["matter_id"] == overrides["matter_id"].upper()
        assert req_body["tenant_id"] == "spatialops"
        assert req_body["kind"] == expected_kind
        if "cad_archetype" in overrides:
            assert req_body["cad_archetype"] == "vertical_stand"
            assert req_body["cad_params"] == {"dim_base_d": 140}
            assert req_body["tenant_slug"] == "acme-wl"
        else:
            assert "cad_archetype" not in req_body
            assert "cad_params" not in req_body
            assert "tenant_slug" not in req_body

    # 4. Verify Respond Drafted (200) expression preserves Stage 02 output + request metadata
    respond_node = _get_node(wf, "Respond Drafted (200)")
    respond_expr = respond_node["parameters"]["responseBody"]
    assert "$('Validate Draft Gate & Payload').first().json" in respond_expr
    assert "$json.cad_archetype ?? null" in respond_expr

    validated_spec = {
        "matter_id": "MAT-20261230-001",
        "doc_type": "spec",
        "kind": "spec",
        "source": "n8n-autodraft",
        "gate": "PRE_BUILD_HUMAN_GATE",
        "isolation": "CLIENT-ISOLATED",
    }
    stage02_spec_resp = {
        "generated": ["MAT-20261230-001_Spec_revA.md"],
        "files": [{"name": "MAT-20261230-001_Spec_revA.md", "size": 512}],
        "state": {"matter_id": "MAT-20261230-001", "gates": {"02": "FILES_PRODUCED"}},
    }
    spec_out = json.loads(
        _eval_n8n_expression(
            respond_expr,
            stage02_spec_resp,
            node_refs={"Validate Draft Gate & Payload": [validated_spec]},
        )
    )
    assert spec_out == {
        "status": "DRAFTED_AWAITING_HUMAN_GATE",
        "matter_id": "MAT-20261230-001",
        "doc_type": "spec",
        "kind": "spec",
        "source": "n8n-autodraft",
        "gate": "PRE_BUILD_HUMAN_GATE",
        "isolation": "CLIENT-ISOLATED",
        "generated": ["MAT-20261230-001_Spec_revA.md"],
        "files": [{"name": "MAT-20261230-001_Spec_revA.md", "size": 512}],
        "state": {"matter_id": "MAT-20261230-001", "gates": {"02": "FILES_PRODUCED"}},
        "cad_archetype": None,
    }

    stage02_cad_resp = {
        **stage02_spec_resp,
        "cad_archetype": "vertical_stand",
    }
    cad_out = json.loads(
        _eval_n8n_expression(
            respond_expr,
            stage02_cad_resp,
            node_refs={"Validate Draft Gate & Payload": [{**validated_spec, "doc_type": "cad", "kind": "cad"}]},
        )
    )
    assert cad_out["cad_archetype"] == "vertical_stand"
    assert cad_out["kind"] == "cad"
