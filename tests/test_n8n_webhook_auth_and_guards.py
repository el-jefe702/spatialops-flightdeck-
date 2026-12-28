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


def _eval_n8n_expression(expr_raw: str, item: dict[str, Any]) -> Any:
    """Evaluate an n8n `={{ ... }}` expression in Node.js with `$json` bound to `item`."""
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")
    raw = expr_raw.strip()
    if raw.startswith("={{") and raw.endswith("}}"):
        expr = raw[3:-2].strip()
    else:
        return raw
    harness = (
        "const $json = JSON.parse(process.argv[1]);\n"
        "const fn = new Function('$json', 'return (' + process.argv[2] + ');');\n"
        "process.stdout.write(JSON.stringify(fn($json)));\n"
    )
    proc = subprocess.run(
        [node_bin, "-e", harness, json.dumps(item), expr],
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
    req = mod.urllib.request.Request("https://n8n.defiantfungi.com/webhook/wf-00-intake")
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
    login_url = "https://spatialops.cloudflareaccess.com/cdn-cgi/access/login/n8n.defiantfungi.com"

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
        "https://n8n.defiantfungi.com",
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
        "https://n8n.defiantfungi.com",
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
        "https://n8n.defiantfungi.com",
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
        "https://n8n.defiantfungi.com",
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
        "https://n8n.defiantfungi.com",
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

    rc = mod.main(["--check-origin", "--base-url", "https://n8n.defiantfungi.com"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "N8N ORIGIN PRE-FLIGHT PASSED" in out
    assert "[PASS] Pre-flight GET /mcp-server/http" in out
    assert "[PASS] Pre-flight GET /webhook/nonexistent-probe-readonly" in out


def test_check_origin_cli_exits_nonzero_on_502_origin_and_302_access_redirect(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_smoke_module()
    login_url = "https://spatialops.cloudflareaccess.com/cdn-cgi/access/login/n8n.defiantfungi.com"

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

    rc = mod.main(["--check-origin", "--base-url", "https://n8n.defiantfungi.com"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "N8N ORIGIN PRE-FLIGHT FAILED" in out
    assert "Origin/gateway error (HTTP 502)" in out
    assert "Cloudflare Access redirect (HTTP 302)" in out
    assert "spatialops.cloudflareaccess.com" in out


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
        return 31, 12, []

    monkeypatch.setattr(mod, "run_smoke_suite", _fake_run_smoke_suite)
    monkeypatch.setattr(
        mod,
        "check_origin",
        lambda base_url, timeout=20.0: (False, ["Pre-flight GET /mcp-server/http (status=502)"]),
    )

    rc_abort = mod.main(["--base-url", "https://n8n.defiantfungi.com"])
    out_abort = capsys.readouterr().out
    assert rc_abort == 1
    assert suite_called is False
    assert "aborting 12-endpoint smoke suite" in out_abort

    rc_skip = mod.main(["--skip-preflight", "--base-url", "https://n8n.defiantfungi.com"])
    out_skip = capsys.readouterr().out
    assert rc_skip == 0
    assert suite_called is True
    assert "N8N WEBHOOK SMOKE TEST PASSED" in out_skip
