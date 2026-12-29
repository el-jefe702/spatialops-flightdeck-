"""Unit tests for backend API and tracked n8n workflow parent brand mark scrubbing."""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
for _p in (str(REPO_ROOT), str(BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app  # type: ignore[import-not-found]
import billing  # type: ignore[import-not-found]
import branding  # type: ignore[import-not-found]
import db  # type: ignore[import-not-found]
import routes_get  # type: ignore[import-not-found]

_PARENT_MARK_RE = re.compile(
    r"SpatialOps|SLCreations|Defiant[\s_-]*Fungi|server726",
    re.IGNORECASE,
)


def _setup_isolated_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "flightdeck.db"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(db_path))
    monkeypatch.setattr(db, "S3_ENABLED", False, raising=False)
    monkeypatch.setattr(app, "DATA_DIR", str(data_dir), raising=False)
    db.init_db()


class _CaptureHandler(app.FlightDeckAPIHandler):
    """In-memory FlightDeckAPIHandler harness for testing GET routes and headers."""

    def __init__(
        self,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        principal: db.AuthPrincipal | None = None,
    ) -> None:
        self.path = path
        self.command = "GET"
        self.request_version = "HTTP/1.1"
        self.headers = headers or {}
        self.principal = principal
        self.tenant_id = (
            principal.tenant_id
            if (principal is not None and not principal.is_admin())
            else None
        )
        self.rfile = io.BytesIO(b"")
        self.wfile = io.BytesIO()
        self.client_address = ("127.0.0.1", 55000)
        self.status_code: int | None = None
        self.response_headers: dict[str, str] = {}
        self.json_body: Any = None

    def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = status_code
        self.json_body = payload

    def send_response(self, code: int, message: str | None = None) -> None:
        self.status_code = code
        self.send_header("Server", self.version_string())

    def send_header(self, keyword: str, value: str) -> None:
        self.response_headers[keyword] = value

    def log_message(self, format: str, *args: Any) -> None:
        return


def _run_n8n_code_node(
    workflow_filename: str,
    node_name: str,
    items: list[dict[str, Any]],
    *,
    prior_nodes: dict[str, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")

    wf = json.loads((REPO_ROOT / "n8n" / workflow_filename).read_text(encoding="utf-8"))
    node = next(n for n in wf["nodes"] if n.get("name") == node_name)
    js_code = str(node["parameters"]["jsCode"])

    harness = (
        "const inputItems = JSON.parse(process.argv[1]).map((j) => ({ json: j }));\n"
        "const prior = JSON.parse(process.argv[2]);\n"
        "const $input = { all: () => inputItems, first: () => inputItems[0] };\n"
        "const $ = (name) => ({\n"
        "  first: () => (prior[name] && prior[name][0] ? { json: prior[name][0] } : undefined),\n"
        "  item: (prior[name] && prior[name][0] ? { json: prior[name][0] } : { json: {} }),\n"
        "});\n"
        "const fn = new Function('$input', '$', process.argv[3]);\n"
        "const out = fn($input, $);\n"
        "process.stdout.write(JSON.stringify(out.map((x) => x.json)));\n"
    )
    res = subprocess.run(
        [node_bin, "-e", harness, json.dumps(items), json.dumps(prior_nodes or {}), js_code],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(res.stdout)


def _eval_n8n_expression(
    expr: str,
    *,
    current_json: dict[str, Any] | None = None,
    prior_nodes: dict[str, dict[str, Any]] | None = None,
) -> Any:
    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node binary not available in PATH")

    raw = expr.strip()
    assert raw.startswith("={{") and raw.endswith("}}")
    js_expr = raw[3:-2].strip()
    harness = (
        "const $json = JSON.parse(process.argv[1]);\n"
        "const prior = JSON.parse(process.argv[2]);\n"
        "const $ = (name) => ({ item: { json: prior[name] || {} }, first: () => ({ json: prior[name] || {} }) });\n"
        "const out = eval('(' + process.argv[3] + ')');\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    res = subprocess.run(
        [node_bin, "-e", harness, json.dumps(current_json or {}), json.dumps(prior_nodes or {}), js_expr],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(res.stdout)


# ---------------------------------------------------------------------------
# Backend API Surface Tests (4 surfaces)
# ---------------------------------------------------------------------------


def test_server_header_and_version_string_are_neutral_without_python_runtime() -> None:
    handler = _CaptureHandler("/api/health")
    ver = handler.version_string()
    assert ver == app.FlightDeckAPIHandler.server_version
    assert not branding.contains_parent_brand(ver)
    assert not _PARENT_MARK_RE.search(ver)
    assert "python" not in ver.lower()

    handler.send_response(200)
    assert handler.response_headers["Server"] == ver
    assert "python" not in handler.response_headers["Server"].lower()


def test_billing_status_omits_internal_avenues_exempt_for_non_internal_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)

    # Direct helper omits internal_avenues_exempt when include_internal_avenues=False
    direct_tenant = billing.get_billing_status("acme-it", include_internal_avenues=False)
    assert "internal_avenues_exempt" not in direct_tenant
    assert not _PARENT_MARK_RE.search(json.dumps(direct_tenant))

    direct_internal = billing.get_billing_status("acme-it", include_internal_avenues=True)
    assert direct_internal["internal_avenues_exempt"] == [
        "SpatialOps, LLC",
        "SLCreations, LLC",
        "Defiant Fungi",
    ]

    # Non-internal_admin roles via GET /api/billing/status
    for role in (db.ROLE_TENANT_ADMIN, db.ROLE_TENANT_OPERATOR, db.ROLE_TENANT_VIEWER):
        tenant_principal = db.AuthPrincipal(
            user_id=f"user-{role}",
            tenant_id="acme-it",
            role=role,
            allowed_avenues=("FieldIT-WhiteLabel",),
            auth_method="tenant_api_key",
        )
        monkeypatch.setattr(
            app,
            "check_request_auth",
            lambda *_a, _p=tenant_principal, **_kw: db.AuthResult(True, 200, {}, principal=_p),
        )
        h = _CaptureHandler(
            "/api/billing/status",
            headers={"X-Tenant-Id": "acme-it"},
            principal=tenant_principal,
        )
        h.do_GET()
        assert h.status_code == 200
        assert "internal_avenues_exempt" not in h.json_body
        assert not _PARENT_MARK_RE.search(json.dumps(h.json_body))

    # internal_admin keeps internal_avenues_exempt
    admin_principal = db.LOCAL_ADMIN_PRINCIPAL
    monkeypatch.setattr(
        app,
        "check_request_auth",
        lambda *_a, _p=admin_principal, **_kw: db.AuthResult(True, 200, {}, principal=_p),
    )
    h_admin = _CaptureHandler(
        "/api/billing/status?tenant_id=acme-it",
        headers={"X-Tenant-Id": "acme-it"},
        principal=admin_principal,
    )
    h_admin.do_GET()
    assert h_admin.status_code == 200
    assert h_admin.json_body["internal_avenues_exempt"] == [
        "SpatialOps, LLC",
        "SLCreations, LLC",
        "Defiant Fungi",
    ]


def test_api_health_neutralizes_service_and_preserves_liveness_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    h = _CaptureHandler("/api/health")
    routes_get.handle_get(h)
    assert h.status_code == 200
    assert h.json_body["status"] == "ok"
    assert h.json_body["db_ok"] is True
    assert h.json_body["service"] == "workspace-api"
    assert not branding.contains_parent_brand(h.json_body["service"])
    assert not _PARENT_MARK_RE.search(h.json_body["service"])


def test_stage02_files_omits_host_folder_for_non_admin_and_preserves_for_admin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _setup_isolated_db(monkeypatch, tmp_path)
    tenant_principal = db.AuthPrincipal(
        user_id="acme-op",
        tenant_id="acme-it",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT-WhiteLabel",),
        auth_method="tenant_api_key",
    )

    # Empty state: non-admin omits host_folder
    monkeypatch.setattr(db, "check_matter_access", lambda *_a, **_kw: (True, None))
    monkeypatch.setattr(db, "get_state", lambda _tid, _mid=None: {"matter_id": None})
    with db.tenant_scope("acme-it"):
        h_empty_tenant = _CaptureHandler(
            "/api/stage02/files",
            headers={"X-Tenant-Id": "acme-it"},
            principal=tenant_principal,
        )
        routes_get.handle_get(h_empty_tenant)
    assert h_empty_tenant.status_code == 200
    assert h_empty_tenant.json_body["empty"] is True
    assert "host_folder" not in h_empty_tenant.json_body
    monkeypatch.undo()
    _setup_isolated_db(monkeypatch, tmp_path)

    # Active matter: non-admin omits host_folder
    st = db.create_matter("acme-it", "MAT-20261228-001", entity="FieldIT-WhiteLabel", isolated=True)
    with db.tenant_scope("acme-it"):
        h_tenant = _CaptureHandler(
            f"/api/stage02/files?matter_id={st['matter_id']}",
            headers={"X-Tenant-Id": "acme-it"},
            principal=tenant_principal,
        )
        routes_get.handle_get(h_tenant)
    assert h_tenant.status_code == 200
    assert h_tenant.json_body["empty"] is False
    assert "host_folder" not in h_tenant.json_body
    assert not _PARENT_MARK_RE.search(json.dumps(h_tenant.json_body))

    # Active matter: internal_admin retains host_folder
    with db.tenant_scope("acme-it"):
        h_admin = _CaptureHandler(
            f"/api/stage02/files?matter_id={st['matter_id']}",
            headers={"X-Tenant-Id": "acme-it"},
            principal=db.LOCAL_ADMIN_PRINCIPAL,
        )
        routes_get.handle_get(h_admin)
    assert h_admin.status_code == 200
    assert h_admin.json_body["host_folder"] == f"data/tenants/acme-it/{st['matter_id']}"


# ---------------------------------------------------------------------------
# Tracked n8n Workflow Tests (11 workflows)
# ---------------------------------------------------------------------------


def test_wf02c_verified_docs_keeps_tenant_brand_on_so_df_slc_free_text_and_neutral_defaults() -> None:
    [out] = _run_n8n_code_node(
        "WF_02c_Verified_Docs.json",
        "Guardrail & Boundary Check",
        [
            {
                "isolation_guard_applied": True,
                "is_external_tenant": True,
                "internal_connectors_allowed": False,
                "tenant_id": "acme-it",
                "brand": "acme-it",
                "entity": "Acme IT Services",
                "matter_id": "MAT-20261228-010",
                "content": "Replaced rack switch so traffic flows over df and slc uplinks",
            }
        ],
    )
    assert out["brand"] == "acme-it"
    assert out["entity"] == "Acme IT Services"

    # External payload omitting brand/entity defaults to neutral white-label values
    [ext_default] = _run_n8n_code_node(
        "WF_02c_Verified_Docs.json",
        "Guardrail & Boundary Check",
        [
            {
                "isolation_guard_applied": True,
                "is_external_tenant": True,
                "tenant_id": "acme-it",
                "matter_id": "MAT-20261228-011",
                "content": "so we should verify the rack",
            }
        ],
    )
    assert ext_default["brand"] == "it_whitelabel"
    assert ext_default["entity"] == "FieldIT-WhiteLabel"
    assert not _PARENT_MARK_RE.search(ext_default["brand"])
    assert not _PARENT_MARK_RE.search(ext_default["entity"])

    # Internal operator keeps internal default and explicit SPATIALOPS/SLCREATIONS/DEFIANTFUNGI tokens
    [internal_out] = _run_n8n_code_node(
        "WF_02c_Verified_Docs.json",
        "Guardrail & Boundary Check",
        [
            {
                "isolation_guard_applied": True,
                "is_external_tenant": False,
                "internal_connectors_allowed": True,
                "tenant_id": "spatialops",
                "isolation": "INTERNAL",
                "content": "SLCREATIONS render check",
            }
        ],
    )
    assert internal_out["brand"] == "slcreations"
    assert internal_out["entity"] == "SLCreations, LLC"

    # HTTP Request node fallback does not reference SpatialOps
    wf = json.loads((REPO_ROOT / "n8n" / "WF_02c_Verified_Docs.json").read_text(encoding="utf-8"))
    http_node = next(n for n in wf["nodes"] if n["name"] == "HTTP Request (POST /api/stage02c/compile)")
    assert not _PARENT_MARK_RE.search(http_node["parameters"]["jsonBody"])


def test_assistant_isolated_ollama_proxy_prompt_is_neutral_and_tenant_scoped() -> None:
    wf = json.loads((REPO_ROOT / "n8n" / "SpatialOps_FlightDeck_Assistant.json").read_text(encoding="utf-8"))
    iso_node = next(n for n in wf["nodes"] if n["name"] == "Isolated Ollama Proxy")
    raw_body = _eval_n8n_expression(
        iso_node["parameters"]["jsonBody"],
        prior_nodes={
            "Normalize Intake Payload": {
                "tenant_id": "acme-it",
                "matter_id": "MAT-20261228-020",
                "chatInput": "Summarize switch install",
                "is_external_tenant": True,
                "isolation": "CLIENT-ISOLATED",
            }
        },
    )
    parsed = json.loads(raw_body)
    assert parsed["tenant_id"] == "acme-it"
    assert parsed["classification"] == "CLIENT-ISOLATED"
    assert "acme-it" in parsed["system"]
    assert "REJECTED_WEEKEND_DISPATCH" in parsed["system"]
    assert "allow_qdrant_768d: false" in parsed["system"]
    assert not _PARENT_MARK_RE.search(parsed["system"])
    assert not branding.contains_parent_brand(parsed["system"])

    fb_node = next(n for n in wf["nodes"] if n["name"] == "Ollama Fallback Proxy")
    fb_raw = _eval_n8n_expression(
        fb_node["parameters"]["jsonBody"],
        prior_nodes={
            "Normalize Intake Payload": {
                "tenant_id": "acme-it",
                "matter_id": "MAT-20261228-020",
                "chatInput": "Summarize switch install",
                "is_external_tenant": True,
                "isolation": "CLIENT-ISOLATED",
            }
        },
    )
    fb_parsed = json.loads(fb_raw)
    assert not _PARENT_MARK_RE.search(fb_parsed["system"])


def test_remaining_nine_workflows_scrub_external_parent_fallbacks_and_preserve_internal() -> None:
    # 1. WF_Common_Isolation_Guard
    [ext_guard] = _run_n8n_code_node(
        "WF_Common_Isolation_Guard.json",
        "Normalize & Enforce Fail-Closed Isolation",
        [{"tenant_id": "acme-it", "matter_id": "MAT-20261228-030"}],
    )
    assert ext_guard["is_external_tenant"] is True
    assert ext_guard["entity"] == "FieldIT-WhiteLabel"

    [rej_guard] = _run_n8n_code_node(
        "WF_Common_Isolation_Guard.json",
        "Normalize & Enforce Fail-Closed Isolation",
        [{"matter_id": "MAT-20261228-030"}],
    )
    assert rej_guard["rejected"] is True
    assert rej_guard["entity"] == "FieldIT-WhiteLabel"

    [int_guard] = _run_n8n_code_node(
        "WF_Common_Isolation_Guard.json",
        "Normalize & Enforce Fail-Closed Isolation",
        [{"tenant_id": "spatialops", "isolation": "INTERNAL"}],
    )
    assert int_guard["is_external_tenant"] is False
    assert int_guard["entity"] == "SpatialOps, LLC"

    # 2. Dynamic_Intake_Compiler
    dyn_wf = json.loads((REPO_ROOT / "n8n" / "Dynamic_Intake_Compiler.json").read_text(encoding="utf-8"))
    form_node = next(n for n in dyn_wf["nodes"] if n["name"] == "Page 1 - Tier 1 Baseline")
    assert not _PARENT_MARK_RE.search(json.dumps(form_node["parameters"]))

    [dyn_merged] = _run_n8n_code_node(
        "Dynamic_Intake_Compiler.json",
        "Merge Intake JSON",
        [{"extra": "ok"}],
        prior_nodes={
            "Page 1 - Tier 1 Baseline": [
                {
                    "Tenant ID": "acme-it",
                    "Job ID": "MAT-20261228-031",
                    "Entity": "Acme MSP",
                    "Project Title": "Rack Upgrade",
                }
            ],
            "Normalize Tier 1 Isolation": [
                {
                    "tenant_id": "acme-it",
                    "job_id": "MAT-20261228-031",
                    "entity": "Acme MSP",
                    "is_external_tenant": True,
                    "is_fieldit": False,
                    "isolation": "CLIENT-ISOLATED",
                }
            ],
        },
    )
    assert dyn_merged["entity"] == "Acme MSP"
    assert dyn_merged["isolation"] == "CLIENT-ISOLATED"

    # 3. WF_03_Rev_Invoicer
    wf03 = json.loads((REPO_ROOT / "n8n" / "WF_03_Rev_Invoicer.json").read_text(encoding="utf-8"))
    wf03_guard = next(n for n in wf03["nodes"] if n["name"] == "Guardrail & Boundary Check")
    assert not _PARENT_MARK_RE.search(wf03_guard["parameters"]["jsCode"])

    [inv_ext] = _run_n8n_code_node(
        "WF_03_Rev_Invoicer.json",
        "Compute Invoice & Draft Payload",
        [
            {
                "isolation_guard_applied": True,
                "is_external_tenant": True,
                "tenant_id": "acme-it",
                "matter_id": "MAT-20261228-032",
            }
        ],
    )
    assert inv_ext["entity"] == "FieldIT-WhiteLabel"
    assert not _PARENT_MARK_RE.search(inv_ext["subject"])

    # 4. WF_00_Intake_Router
    [rtr_ext] = _run_n8n_code_node(
        "WF_00_Intake_Router.json",
        "Normalize & Validate Intake",
        [
            {
                "is_external_tenant": True,
                "internal_connectors_allowed": False,
                "source": "telegram",
                "args": "DF switch check",
            }
        ],
    )
    assert rtr_ext["avenue"] == "FieldIT-WhiteLabel"
    assert not _PARENT_MARK_RE.search(rtr_ext["avenue"])

    # 5. SpatialOps_FlightDeck_Intake
    intake_wf = json.loads((REPO_ROOT / "n8n" / "SpatialOps_FlightDeck_Intake.json").read_text(encoding="utf-8"))
    norm_node = next(n for n in intake_wf["nodes"] if n["name"] == "Normalize Entity & Intake")
    ent_expr = next(
        a["value"] for a in norm_node["parameters"]["assignments"]["assignments"] if a["name"] == "entity"
    )
    assert _eval_n8n_expression(ent_expr, current_json={"is_external_tenant": True, "entity": "Acme MSP"}) == "Acme MSP"
    assert _eval_n8n_expression(ent_expr, current_json={"is_external_tenant": True}) == "FieldIT-WhiteLabel"
    assert _eval_n8n_expression(ent_expr, current_json={"is_external_tenant": False, "entity": "SpatialOps, LLC"}) == "SpatialOps"

    # 6-9. WF_02b, WF_01b, WF_04, WF_05 external entity defaults
    downstream_checks = [
        ("WF_02b_Client_Dossier.json", "Guardrail & Boundary Check"),
        ("WF_01b_Viability_Gate.json", "Guardrail & Boundary Check"),
        ("WF_04_Drive_Catalog.json", "Drive Org & Dedup Engine"),
        ("WF_05_RSI_Audit.json", "Friction Audit & Priority Scorer"),
    ]
    for fname, node_name in downstream_checks:
        [ext_res] = _run_n8n_code_node(
            fname,
            node_name,
            [
                {
                    "isolation_guard_applied": True,
                    "is_external_tenant": True,
                    "internal_connectors_allowed": False,
                    "tenant_id": "acme-it",
                    "matter_id": "MAT-20261228-040",
                }
            ],
        )
        assert ext_res["entity"] == "FieldIT-WhiteLabel", f"{fname} leaked entity: {ext_res['entity']}"
        assert not _PARENT_MARK_RE.search(ext_res["entity"]), f"{fname} leaked parent mark"

        [int_res] = _run_n8n_code_node(
            fname,
            node_name,
            [
                {
                    "isolation_guard_applied": True,
                    "is_external_tenant": False,
                    "internal_connectors_allowed": True,
                    "tenant_id": "spatialops",
                    "isolation": "INTERNAL",
                    "matter_id": "MAT-20261228-041",
                }
            ],
        )
        assert int_res["entity"] == "SpatialOps, LLC", f"{fname} broke internal default"
