"""Comprehensive tests for unified Typst catalog, tenant_template_defaults, RLS, and compile propagation."""
from __future__ import annotations

import hashlib
import http.server
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.typst_container

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
for _p in (str(REPO_ROOT), str(BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend import app as app_mod  # noqa: E402
from backend import db, doc_helpers  # noqa: E402


EXPECTED_11_TEMPLATES = sorted(
    [
        "discovery_brief",
        "field_runsheet",
        "handoff_signoff",
        "letterhead",
        "print_pack_brochure",
        "print_pack_cards",
        "print_pack_datasheet",
        "print_pack_workbook",
        "qa_audit_certificate",
        "quote_sow",
        "whitelabel_brand_kit",
    ]
)

CUSTOM_TENANT_BRAND: dict[str, str] = {
    "entity": "it_whitelabel",
    "display_name": "Acme Field Ops",
    "tagline": "Precision Telemetry Dispatch",
    "issuer_line": "Acme Field Ops LLC · Managed Field Engineering",
    "logo_path": "",
    "primary": "#112233",
    "background": "#0A0E17",
    "accent": "#22D3EE",
    "panel": "#131C2E",
    "masthead_text": "#F8FAFC",
    "rule": "#334155",
    "muted": "#94A3B8",
    "text": "#0F172A",
    "font_heading": "Space Grotesk",
    "font_body": "Inter",
    "font_mono": "JetBrains Mono",
    "font_caption": "Inter",
}


def _http_json(
    base_url: str,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"raw": body}
        return exc.code, parsed


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate SQLite DB and DATA_DIR per test and start an ephemeral FlightDeck HTTP server."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = str(data_dir / "flightdeck.db")

    monkeypatch.setenv("FLIGHTDECK_DATA_DIR", str(data_dir))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("FLIGHTDECK_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("FLIGHTDECK_API_TOKEN", raising=False)
    monkeypatch.delenv("FLIGHTDECK_ALLOW_LEGACY_FALLBACK", raising=False)

    for mod_name in ("db", "backend.db"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            monkeypatch.setattr(mod, "DATA_DIR", str(data_dir))
            monkeypatch.setattr(mod, "DB_PATH", db_path)
            if hasattr(mod, "_INITIALIZED_TARGET"):
                monkeypatch.setattr(mod, "_INITIALIZED_TARGET", None)
    db.init_db()
    if "db" in sys.modules and sys.modules["db"] is not db:
        sys.modules["db"].init_db()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), app_mod.FlightDeckAPIHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}", data_dir
    finally:
        server.shutdown()
        server.server_close()


def _parse_typst_inputs(cmd: list[str]) -> dict[str, str]:
    inputs: dict[str, str] = {}
    i = 0
    while i < len(cmd):
        if cmd[i] == "--input" and i + 1 < len(cmd):
            kv = cmd[i + 1]
            if "=" in kv:
                k, v = kv.split("=", 1)
                inputs[k] = v
            i += 2
        else:
            i += 1
    return inputs


def _install_fake_typst(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Intercept subprocess.run/check_output for typst to capture CLI args, payloads, and emit deterministic PDFs."""
    calls: list[dict[str, Any]] = []
    real_run = subprocess.run
    real_check_output = subprocess.check_output

    def fake_check_output(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]).endswith("typst") and "--version" in cmd:
            return "typst 0.15.1 (00000000)\n"
        return real_check_output(cmd, *args, **kwargs)

    def fake_run(cmd: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]).endswith("typst"):
            cmd_list = [str(c) for c in cmd]
            if "--version" in cmd_list:
                return subprocess.CompletedProcess(cmd_list, 0, stdout="typst 0.15.1 (00000000)\n", stderr="")
            if "compile" in cmd_list:
                inputs = _parse_typst_inputs(cmd_list)
                root_idx = cmd_list.index("--root") + 1
                root_dir = cmd_list[root_idx]
                out_pdf = cmd_list[-1]
                payload_obj: dict[str, Any] | None = None
                if "payload" in inputs:
                    payload_obj = json.loads(inputs["payload"])
                elif "payload_file" in inputs:
                    rel_pf = inputs["payload_file"].lstrip("/")
                    pf_abs = os.path.join(root_dir, rel_pf)
                    if os.path.isfile(pf_abs):
                        payload_obj = json.loads(Path(pf_abs).read_text(encoding="utf-8"))
                typ_src_path = cmd_list[-2]
                typ_src_text = Path(typ_src_path).read_text(encoding="utf-8") if os.path.isfile(typ_src_path) else ""
                calls.append(
                    {
                        "cmd": cmd_list,
                        "inputs": inputs,
                        "payload": payload_obj,
                        "typ_src": typ_src_text,
                        "root": root_dir,
                    }
                )
                # Write deterministic PDF bytes keyed by inputs + payload + creation timestamp
                ts_idx = cmd_list.index("--creation-timestamp") + 1 if "--creation-timestamp" in cmd_list else -1
                ts_val = cmd_list[ts_idx] if ts_idx > 0 else "0"
                # Strip ephemeral temp paths from brand_logo if any
                stable_inputs = {k: v for k, v in inputs.items() if k != "payload_file"}
                digest_src = json.dumps(
                    {"ts": ts_val, "inputs": stable_inputs, "payload": payload_obj},
                    sort_keys=True,
                ).encode("utf-8")
                pdf_content = b"%PDF-1.7\n%" + hashlib.sha256(digest_src).hexdigest().encode("ascii") + b"\n%%EOF\n"
                os.makedirs(os.path.dirname(os.path.abspath(out_pdf)), exist_ok=True)
                with open(out_pdf, "wb") as fh:
                    fh.write(pdf_content)
                return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    return calls


# ---------------------------------------------------------------------------
# 1. Unified 11-Template Catalog
# ---------------------------------------------------------------------------


def test_unified_catalog_returns_11_templates_and_excludes_partials(
    isolated_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _ = isolated_env
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "admin-catalog-token")
    local_list = doc_helpers.list_typst_templates()
    local_names = sorted(t["name"] for t in local_list)
    assert local_names == EXPECTED_11_TEMPLATES
    assert "brand_theme" not in local_names
    assert "print_pack_helpers" not in local_names

    status, body = _http_json(
        base_url,
        "GET",
        "/api/templates",
        headers={"Authorization": "Bearer admin-catalog-token"},
    )
    assert status == 200
    api_templates = body["templates"]
    assert len(api_templates) == 11
    api_names = sorted(t["name"] for t in api_templates)
    assert api_names == EXPECTED_11_TEMPLATES

    required_keys = {
        "name",
        "title",
        "filename",
        "path",
        "category",
        "stage",
        "description",
        "example_payload",
        "supports_payload_file",
        "supports_inline_payload",
        "supported_modes",
        "compile_endpoint",
    }
    by_name = {t["name"]: t for t in api_templates}
    for name in EXPECTED_11_TEMPLATES:
        tpl = by_name[name]
        missing = required_keys - set(tpl.keys())
        assert not missing, f"Template {name} missing keys: {missing}"
        assert tpl["description"], f"Template {name} has empty description"
        assert tpl["example_payload"], f"Template {name} has empty example_payload"
        assert tpl["compile_endpoint"].startswith("/api/")

    # Print Pack templates carry print-pack metadata
    for pp_name in ("print_pack_datasheet", "print_pack_workbook", "print_pack_cards", "print_pack_brochure"):
        pp = by_name[pp_name]
        assert pp["category"] == "print_pack"
        assert pp["stage"] == "print-pack"
        assert pp["supported_modes"] == ["digital", "print"]
        assert pp["supported_page_sizes"] == ["us-letter", "a4"]
        assert pp["compile_endpoint"] == "/api/print-pack/compile"
    assert "business_card" in by_name["print_pack_cards"]["supported_card_modes"]


# ---------------------------------------------------------------------------
# 2. Database Schema & PostgreSQL RLS Policy Verification
# ---------------------------------------------------------------------------


def test_postgres_rls_policy_created_for_tenant_template_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "tenant_template_defaults" in db._RLS_TABLES
    pg_ddl = "\n".join(db._POSTGRES_SCHEMA_STATEMENTS)
    assert "CREATE TABLE IF NOT EXISTS tenant_template_defaults" in pg_ddl
    for col in ("tenant_id", "enabled_templates_json", "shared_defaults_json", "created_at", "updated_at"):
        assert col in pg_ddl

    # Verify deploy/postgres/init-rls.sql mirrors table, RLS policy, and GRANT
    init_sql = (REPO_ROOT / "deploy" / "postgres" / "init-rls.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS tenant_template_defaults" in init_sql
    assert "ALTER TABLE tenant_template_defaults ENABLE ROW LEVEL SECURITY;" in init_sql
    assert "ALTER TABLE tenant_template_defaults FORCE ROW LEVEL SECURITY;" in init_sql
    assert "CREATE POLICY tenant_isolation ON tenant_template_defaults" in init_sql

    # Verify _apply_postgres_schema executes ENABLE, FORCE, and CREATE POLICY on tenant_template_defaults
    executed: list[str] = []

    class _FakeConn:
        def __enter__(self) -> "_FakeConn":
            return self

        def __exit__(self, *exc: Any) -> None:
            return None

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> None:
            executed.append(sql)

        def commit(self) -> None:
            return None

    class _FakePsycopg:
        @staticmethod
        def connect(*args: Any, **kwargs: Any) -> _FakeConn:
            return _FakeConn()

    class _FakeRows:
        dict_row = object()

    monkeypatch.setitem(sys.modules, "psycopg", _FakePsycopg)
    monkeypatch.setitem(sys.modules, "psycopg.rows", _FakeRows)

    db._apply_postgres_schema("postgresql://fake/test")

    assert "ALTER TABLE tenant_template_defaults ENABLE ROW LEVEL SECURITY" in executed
    assert "ALTER TABLE tenant_template_defaults FORCE ROW LEVEL SECURITY" in executed
    assert any(
        "CREATE POLICY tenant_isolation ON tenant_template_defaults" in stmt
        and "app.current_tenant_id" in stmt
        for stmt in executed
    )


# ---------------------------------------------------------------------------
# 3. Authenticated GET/PUT /api/tenant/template-defaults & Cross-Tenant Isolation
# ---------------------------------------------------------------------------


def test_template_defaults_api_auth_validation_and_cross_tenant_rejection(
    isolated_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _ = isolated_env
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "admin-secret-token")

    key_a = db.create_tenant_api_key("tenant-alpha", role="tenant_operator", label="alpha-op")["api_key"]
    key_b = db.create_tenant_api_key("tenant-beta", role="tenant_operator", label="beta-op")["api_key"]
    key_viewer = db.create_tenant_api_key("tenant-alpha", role="tenant_viewer", label="alpha-viewer")["api_key"]

    # Unauthenticated request rejected with 401
    code, _ = _http_json(base_url, "GET", "/api/tenant/template-defaults")
    assert code == 401

    # Initial GET returns unconfigured defaults for tenant-alpha
    code, data = _http_json(
        base_url,
        "GET",
        "/api/tenant/template-defaults",
        headers={"Authorization": f"Bearer {key_a}"},
    )
    assert code == 200
    assert data["tenant_id"] == "tenant-alpha"
    assert data["configured"] is False
    assert data["enabled_templates"] == []

    # Viewer role cannot PUT
    code, _ = _http_json(
        base_url,
        "PUT",
        "/api/tenant/template-defaults",
        headers={"Authorization": f"Bearer {key_viewer}"},
        payload={"enabled_templates": ["letterhead"], "shared_defaults": {}},
    )
    assert code == 403

    # Unknown template name rejected (422)
    code, err = _http_json(
        base_url,
        "PUT",
        "/api/tenant/template-defaults",
        headers={"Authorization": f"Bearer {key_a}"},
        payload={"enabled_templates": ["print_pack_helpers"], "shared_defaults": {}},
    )
    assert code == 422
    assert err["error"] == "invalid_enabled_templates"

    # Parent brand strings in shared_defaults rejected (422)
    code, err = _http_json(
        base_url,
        "PUT",
        "/api/tenant/template-defaults",
        headers={"Authorization": f"Bearer {key_a}"},
        payload={
            "enabled_templates": ["letterhead"],
            "shared_defaults": {"issuer_line": "SpatialOps, LLC"},
        },
    )
    assert code == 422
    assert err["error"] == "parent_brand_forbidden"
    assert "issuer_line" in err["fields"]

    # Valid PUT persists and subsequent GET restores state
    code, saved = _http_json(
        base_url,
        "PUT",
        "/api/tenant/template-defaults",
        headers={"Authorization": f"Bearer {key_a}"},
        payload={
            "enabled_templates": ["letterhead", "quote_sow", "print_pack_datasheet"],
            "shared_defaults": {
                "issuer_line": "Alpha Field Ops LLC",
                "signatory_name": "Elena Rostova",
                "signatory_title": "VP Field Engineering",
                "payment_terms": "Net 30 · ACH Preferred",
                "default_classification": "CONFIDENTIAL",
            },
        },
    )
    assert code == 200
    assert saved["ok"] is True
    assert saved["configured"] is True
    assert saved["enabled_templates"] == ["letterhead", "quote_sow", "print_pack_datasheet"]
    assert saved["shared_defaults"]["signatory_name"] == "Elena Rostova"

    code, reloaded = _http_json(
        base_url,
        "GET",
        "/api/tenant/template-defaults",
        headers={"Authorization": f"Bearer {key_a}"},
    )
    assert code == 200
    assert reloaded["configured"] is True
    assert reloaded["enabled_templates"] == ["letterhead", "quote_sow", "print_pack_datasheet"]
    assert reloaded["shared_defaults"]["payment_terms"] == "Net 30 · ACH Preferred"

    # Cross-tenant READ rejected (tenant-beta token asking for tenant-alpha)
    code, err = _http_json(
        base_url,
        "GET",
        "/api/tenant/template-defaults?tenant_id=tenant-alpha",
        headers={"Authorization": f"Bearer {key_b}"},
    )
    assert code == 403
    assert err["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Cross-tenant WRITE rejected (tenant-beta token trying to overwrite tenant-alpha)
    code, err = _http_json(
        base_url,
        "PUT",
        "/api/tenant/template-defaults",
        headers={"Authorization": f"Bearer {key_b}"},
        payload={
            "tenant_id": "tenant-alpha",
            "enabled_templates": [],
            "shared_defaults": {"issuer_line": "Hijacked Corp"},
        },
    )
    assert code == 403
    assert err["error"] == "FORBIDDEN_TENANT_SCOPE"

    # Verify tenant-alpha data is untouched
    alpha_row = db.get_tenant_template_defaults("tenant-alpha")
    assert alpha_row is not None
    assert alpha_row["shared_defaults"]["issuer_line"] == "Alpha Field Ops LLC"


# ---------------------------------------------------------------------------
# 4. Tenant Brand & Defaults Propagation Across All 5 Compile Routes + Print Pack
# ---------------------------------------------------------------------------


def test_all_compile_routes_propagate_tenant_brand_and_merge_defaults(
    isolated_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _ = isolated_env
    calls = _install_fake_typst(monkeypatch)

    tid = "acme-field"
    db.ensure_tenant(tid, "Acme Field Ops")
    db.upsert_subscription(tid, plan_id="enterprise", status="active", provisioned=True)
    db.upsert_tenant_brand(tid, CUSTOM_TENANT_BRAND)
    db.upsert_tenant_template_defaults(
        tid,
        EXPECTED_11_TEMPLATES,
        {
            "issuer_line": "Acme Field Ops LLC · Managed Field Engineering",
            "signatory_name": "Morgan Hale",
            "signatory_title": "Director of Field Operations",
            "payment_terms": "Net 30 · 50% Deposit",
            "default_classification": "CONFIDENTIAL",
        },
    )
    acme_key = db.create_tenant_api_key(
        tid,
        role="tenant_operator",
        allowed_avenues=list(db.ALL_AVENUES),
        label="acme-op",
    )["api_key"]
    auth_hdr = {"Authorization": f"Bearer {acme_key}"}

    # Create a white-label matter under acme-field
    created = db.create_matter(
        tid,
        entity="FieldIT",
        isolated=True,
        nickname="Acme Cutover Site 07",
        intake_summary="Rack cutover and PoE switch deployment.",
    )
    mid = created["matter_id"]

    # 4a. Letterhead compile (defaults applied + explicit override respected + deterministic SHA-256)
    calls.clear()
    code, lh1 = _http_json(
        base_url,
        "POST",
        "/api/templates/letterhead/compile",
        headers=auth_hdr,
        payload={
            "matter_id": mid,
            "payload": {
                "subject": "Site Cutover Notice",
                "paragraphs": ["Deployment scheduled for Friday 22:00 UTC."],
            },
        },
    )
    assert code == 200, lh1
    assert len(calls) == 1
    assert calls[0]["inputs"]["brand_name"] == "Acme Field Ops"
    assert calls[0]["inputs"]["brand_primary"] == "#112233"
    assert calls[0]["inputs"]["brand_name"] != "IT Field Services"
    assert calls[0]["payload"]["sender"]["name"] == "Morgan Hale"
    assert calls[0]["payload"]["sender"]["title"] == "Director of Field Operations"
    assert calls[0]["payload"]["sender"]["organization"] == "Acme Field Ops LLC · Managed Field Engineering"
    assert calls[0]["payload"]["classification"] == "CONFIDENTIAL"

    # Back-to-back deterministic run produces identical SHA-256
    code, lh2 = _http_json(
        base_url,
        "POST",
        "/api/templates/letterhead/compile",
        headers=auth_hdr,
        payload={
            "matter_id": mid,
            "payload": {
                "subject": "Site Cutover Notice",
                "paragraphs": ["Deployment scheduled for Friday 22:00 UTC."],
            },
        },
    )
    assert code == 200
    assert lh1["pdf_sha256"] == lh2["pdf_sha256"]

    # Explicit override wins over tenant default
    calls.clear()
    code, _ = _http_json(
        base_url,
        "POST",
        "/api/templates/letterhead/compile",
        headers=auth_hdr,
        payload={
            "matter_id": mid,
            "payload": {
                "subject": "Override Check",
                "classification": "CLIENT-ISOLATED",
                "sender": {"name": "Custom Signer"},
            },
        },
    )
    assert code == 200
    assert calls[0]["payload"]["classification"] == "CLIENT-ISOLATED"
    assert calls[0]["payload"]["sender"]["name"] == "Custom Signer"
    assert calls[0]["payload"]["sender"]["title"] == "Director of Field Operations"

    # 4b. Dynamic template compile (POST /api/templates/compile)
    calls.clear()
    code, dyn = _http_json(
        base_url,
        "POST",
        "/api/templates/compile",
        headers=auth_hdr,
        payload={
            "template": "qa_audit_certificate",
            "matter_id": mid,
            "payload": {"status": "VERIFIED"},
        },
    )
    assert code == 200
    assert dyn["white_label"] is True
    assert calls[0]["inputs"]["brand_name"] == "Acme Field Ops"
    assert calls[0]["inputs"]["brand_primary"] == "#112233"
    assert calls[0]["payload"]["auditor"]["name"] == "Morgan Hale"
    assert calls[0]["payload"]["auditor"]["role"] == "Director of Field Operations"
    assert calls[0]["payload"]["classification"] == "CONFIDENTIAL"

    # 4c. Lifecycle template compile (POST /api/stage03m1/quote_sow)
    calls.clear()
    code, lc = _http_json(
        base_url,
        "POST",
        "/api/stage03m1/quote_sow",
        headers=auth_hdr,
        payload={"matter_id": mid, "payload": {"title": "Cutover Commercial SOW"}},
    )
    assert code == 200
    assert lc["white_label"] is True
    assert calls[0]["inputs"]["brand_name"] == "Acme Field Ops"
    assert calls[0]["inputs"]["brand_primary"] == "#112233"
    assert calls[0]["payload"]["provider_rep"] == "Morgan Hale, Director of Field Operations"
    assert calls[0]["payload"]["payment_terms"] == "Net 30 · 50% Deposit"
    assert calls[0]["payload"]["classification"] == "CONFIDENTIAL"

    # 4d. Stage 02c compile (POST /api/stage02c/compile) — tenant_id resolved from auth (not body)
    db.update_state(
        tid,
        {
            "matter_id": mid,
            "pricing_tier": "PILOT_ZERO",
            "gates": {"00": "PASS", "01": "PASS", "02": "PASS", "03-M1": "APPROVED", "03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )
    calls.clear()
    code, s02c = _http_json(
        base_url,
        "POST",
        "/api/stage02c/compile",
        headers=auth_hdr,
        payload={"matter_id": mid},
    )
    assert code == 200, s02c
    assert s02c["brand"] == "it_whitelabel"
    assert calls[0]["inputs"]["brand_name"] == "Acme Field Ops"
    assert calls[0]["inputs"]["brand_primary"] == "#112233"

    # 4e. Stage 03-M2 invoice compile (POST /api/stage03m2/invoice) — tenant_id resolved from auth
    db.update_state(
        tid,
        {"matter_id": mid, "gates": {"02c": "PASS", "03-m1": "APPROVED"}},
        allow_quote_approval=True,
        allow_protected_gates=True,
    )
    calls.clear()
    code, s03m2 = _http_json(
        base_url,
        "POST",
        "/api/stage03m2/invoice",
        headers=auth_hdr,
        payload={"matter_id": mid},
    )
    assert code == 200, s03m2
    assert s03m2["brand"] == "it_whitelabel"
    assert calls[0]["inputs"]["brand_name"] == "Acme Field Ops"
    assert calls[0]["inputs"]["brand_primary"] == "#112233"
    assert "Acme Field Ops LLC" in calls[0]["typ_src"]
    for parent_mark in ("SpatialOps", "SLCreations", "Defiant Fungi"):
        assert parent_mark not in calls[0]["typ_src"]

    # 4f. Print Pack compile (POST /api/print-pack/compile)
    calls.clear()
    code, pp = _http_json(
        base_url,
        "POST",
        "/api/print-pack/compile",
        headers=auth_hdr,
        payload={
            "template": "cards",
            "matter_id": mid,
            "white_label": True,
            "payload": {"card_mode": "business_card"},
        },
    )
    assert code == 200
    assert pp["white_label"] is True
    assert calls[0]["inputs"]["brand_name"] == "Acme Field Ops"
    assert calls[0]["inputs"]["brand_primary"] == "#112233"
    assert calls[0]["payload"]["person_name"] == "Morgan Hale"
    assert calls[0]["payload"]["person_title"] == "Director of Field Operations"

    # 4g. Fail-closed on conflicting brand_override during white-label compile
    code, conflict = _http_json(
        base_url,
        "POST",
        "/api/templates/compile",
        headers=auth_hdr,
        payload={
            "template": "field_runsheet",
            "matter_id": mid,
            "brand_override": "SpatialOps",
            "payload": {},
        },
    )
    assert code == 422
    assert conflict["error"] == "invalid_brand"


def test_branding_html_contains_fourth_tab_and_survey_controls() -> None:
    html = (REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "branding.html").read_text(encoding="utf-8")
    for elem_id in (
        'id="tab-templates"',
        'id="panel-templates"',
        'id="toggle-enable-all-templates"',
        'id="template-switches-list"',
        'id="input-default-issuer-line"',
        'id="input-default-signatory-name"',
        'id="input-default-signatory-title"',
        'id="input-default-payment-terms"',
        'id="select-default-classification"',
        'id="btn-save-template-defaults"',
    ):
        assert elem_id in html, f"branding.html missing {elem_id}"
