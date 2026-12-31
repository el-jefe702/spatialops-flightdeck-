"""Targeted tests for canonical white-label tenant defaults, legacy fallback, and unified merge precedence."""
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

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
BRANDING_UI_JS_PATH = (
    REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "flightdeck-branding-ui.js"
)
for _p in (str(REPO_ROOT), str(BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app as app_mod
import branding
import db
import doc_helpers
import print_pack
import template_schemas


APEX_TENANT_ID = "tenant-fieldit-apex-field"
APEX_SLUG = "apex-field"

APEX_BRAND: dict[str, str] = {
    "entity": "it_whitelabel",
    "display_name": "Apex Field Systems",
    "tagline": "Deterministic Field Engineering",
    "issuer_line": "Apex Field Systems LLC",
    "logo_path": "",
    "primary": "#1E3A8A",
    "background": "#0B1120",
    "accent": "#38BDF8",
    "panel": "#111827",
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
        except ValueError:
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
    monkeypatch.setenv("REQUIRE_CF_ACCESS_JWT", "false")

    for mod_name in ("db", "backend.db"):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            monkeypatch.setattr(mod, "DATA_DIR", str(data_dir))
            monkeypatch.setattr(mod, "DB_PATH", db_path)
            if hasattr(mod, "reset_storage_cache"):
                mod.reset_storage_cache()
            if hasattr(mod, "reset_init_state"):
                mod.reset_init_state()
            elif hasattr(mod, "_INITIALIZED_TARGET"):
                monkeypatch.setattr(mod, "_INITIALIZED_TARGET", None)
    db.init_db()
    if "backend.db" in sys.modules and sys.modules["backend.db"] is not db:
        sys.modules["backend.db"].init_db()

    template_schemas.reset_preview_rate_limits()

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
    """Intercept subprocess calls to typst and capture compiled payload JSONs deterministically."""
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
                payload_obj: dict[str, Any] = {}
                if "payload_file" in inputs:
                    rel = inputs["payload_file"].lstrip("/")
                    p_abs = os.path.join(root_dir, rel)
                    if os.path.isfile(p_abs):
                        with open(p_abs, "r", encoding="utf-8") as fh:
                            payload_obj = json.load(fh)
                elif "payload" in inputs:
                    payload_obj = json.loads(inputs["payload"])

                calls.append({"cmd": cmd_list, "inputs": inputs, "payload": payload_obj})
                digest_seed = json.dumps({"inputs": inputs, "payload": payload_obj}, sort_keys=True).encode("utf-8")
                fake_pdf = b"%PDF-1.7\n%" + hashlib.sha256(digest_seed).hexdigest().encode("ascii") + b"\n%%EOF\n"
                os.makedirs(os.path.dirname(out_pdf), exist_ok=True)
                with open(out_pdf, "wb") as pf:
                    pf.write(fake_pdf)
                return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


# ---------------------------------------------------------------------------
# 1. Non-admin bare-slug acceptance & fail-closed cross-tenant rejection
# ---------------------------------------------------------------------------


def test_non_admin_whitelabel_operator_bare_slug_200_and_cross_tenant_403(
    isolated_env,
) -> None:
    base_url, _ = isolated_env
    db.ensure_tenant(APEX_TENANT_ID, "Apex Field Systems")
    apex_key = db.create_tenant_api_key(
        APEX_TENANT_ID,
        role="tenant_operator",
        label="apex-op",
    )["api_key"]
    auth = {"Authorization": f"Bearer {apex_key}"}

    # GET with bare slug ?tenant_id=apex-field and X-Tenant-Id: apex-field returns 200
    code, initial = _http_json(
        base_url,
        "GET",
        f"/api/tenant/template-defaults?tenant_id={APEX_SLUG}",
        headers={**auth, "X-Tenant-Id": APEX_SLUG},
    )
    assert code == 200, initial
    assert initial["tenant_id"] == APEX_TENANT_ID
    assert initial["configured"] is False

    # PUT with bare slug in query, header, and body persists under canonical tenant-fieldit-apex-field
    code, saved = _http_json(
        base_url,
        "PUT",
        f"/api/tenant/template-defaults?tenant_id={APEX_SLUG}",
        headers={**auth, "X-Tenant-Id": APEX_SLUG},
        payload={
            "tenant_id": APEX_SLUG,
            "enabled_templates": ["quote_sow", "print_pack_datasheet"],
            "shared_defaults": {
                "issuer_line": "Apex Field Systems LLC",
                "signatory_name": "Nadia Park",
                "signatory_title": "Principal Field Architect",
                "payment_terms": "Net 30 · ACH",
                "default_classification": "CONFIDENTIAL",
            },
        },
    )
    assert code == 200, saved
    assert saved["ok"] is True
    assert saved["tenant_id"] == APEX_TENANT_ID
    assert saved["shared_defaults"]["signatory_name"] == "Nadia Park"

    # Verify DB persisted under canonical key and NOT bare slug
    assert db.get_tenant_template_defaults(APEX_TENANT_ID) is not None
    assert db.get_tenant_template_defaults(APEX_SLUG) is None

    # Subsequent GET with bare slug returns persisted canonical values
    code, reloaded = _http_json(
        base_url,
        "GET",
        f"/api/tenant/template-defaults?tenant_id={APEX_SLUG}",
        headers=auth,
    )
    assert code == 200, reloaded
    assert reloaded["configured"] is True
    assert reloaded["shared_defaults"]["payment_terms"] == "Net 30 · ACH"

    # Cross-tenant GET/PUT with any other tenant slug fails closed with HTTP 403 FORBIDDEN_TENANT_SCOPE
    for foreign in ("other-slug", "tenant-fieldit-other-slug", "tenant-alpha"):
        code, err = _http_json(
            base_url,
            "GET",
            f"/api/tenant/template-defaults?tenant_id={foreign}",
            headers=auth,
        )
        assert code == 403, (foreign, err)
        assert err["error"] == "FORBIDDEN_TENANT_SCOPE"

        code, err = _http_json(
            base_url,
            "PUT",
            f"/api/tenant/template-defaults?tenant_id={foreign}",
            headers=auth,
            payload={
                "tenant_id": foreign,
                "enabled_templates": ["letterhead"],
                "shared_defaults": {"issuer_line": "Unauthorized"},
            },
        )
        assert code == 403, (foreign, err)
        assert err["error"] == "FORBIDDEN_TENANT_SCOPE"


# ---------------------------------------------------------------------------
# 2. Admin bare-slug canonicalization on PUT & conflict detection
# ---------------------------------------------------------------------------


def test_admin_put_bare_slug_writes_canonical_key_and_resolves_shared_defaults(
    isolated_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _ = isolated_env
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "admin-secret-token")
    admin_hdr = {"Authorization": "Bearer admin-secret-token"}

    code, saved = _http_json(
        base_url,
        "PUT",
        f"/api/tenant/template-defaults?tenant_id={APEX_SLUG}",
        headers={**admin_hdr, "X-Tenant-Id": APEX_SLUG},
        payload={
            "tenant_id": APEX_SLUG,
            "enabled_templates": ["letterhead", "quote_sow"],
            "shared_defaults": {
                "issuer_line": "Apex Field Ops Admin LLC",
                "signatory_name": "Devon Brooks",
                "signatory_title": "VP Operations",
                "payment_terms": "Net 45",
                "default_classification": "RESTRICTED",
            },
        },
    )
    assert code == 200, saved
    assert saved["tenant_id"] == APEX_TENANT_ID

    # Persisted under canonical key only
    canonical_row = db.get_tenant_template_defaults(APEX_TENANT_ID)
    assert canonical_row is not None
    assert canonical_row["shared_defaults"]["issuer_line"] == "Apex Field Ops Admin LLC"
    assert db.get_tenant_template_defaults(APEX_SLUG) is None

    # get_tenant_shared_defaults resolves canonical key cleanly
    shared = doc_helpers.get_tenant_shared_defaults(APEX_TENANT_ID)
    assert shared["issuer_line"] == "Apex Field Ops Admin LLC"
    assert shared["signatory_name"] == "Devon Brooks"
    assert shared["payment_terms"] == "Net 45"

    # Matching bare + canonical across query/header is accepted (no false conflict)
    code, ok_resp = _http_json(
        base_url,
        "GET",
        f"/api/tenant/template-defaults?tenant_id={APEX_SLUG}",
        headers={**admin_hdr, "X-Tenant-Id": APEX_TENANT_ID},
    )
    assert code == 200, ok_resp
    assert ok_resp["tenant_id"] == APEX_TENANT_ID

    # Conflicting tenant slugs in admin request still fail closed with 403
    code, conflict_err = _http_json(
        base_url,
        "GET",
        f"/api/tenant/template-defaults?tenant_id={APEX_SLUG}",
        headers={**admin_hdr, "X-Tenant-Id": "other-tenant"},
    )
    assert code == 403, conflict_err
    assert conflict_err["error"] == "FORBIDDEN_TENANT_SCOPE"


# ---------------------------------------------------------------------------
# 3. Legacy bare-slug read fallback & canonical superseding
# ---------------------------------------------------------------------------


def test_legacy_bare_slug_fallback_and_canonical_superseding(
    isolated_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _ = isolated_env
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "admin-secret-token")
    db.ensure_tenant(APEX_TENANT_ID, "Apex Field Systems")
    apex_key = db.create_tenant_api_key(APEX_TENANT_ID, role="tenant_operator", label="apex-op")["api_key"]
    apex_auth = {"Authorization": f"Bearer {apex_key}"}

    # Seed a legacy bare-slug __shared__ row directly in DB (pre-fix admin write)
    db.upsert_tenant_template_defaults(
        APEX_SLUG,
        ["letterhead"],
        {
            "issuer_line": "Legacy Bare Apex LLC",
            "signatory_name": "Legacy Signer",
            "signatory_title": "Director",
            "payment_terms": "Net 15 Legacy",
            "default_classification": "CONFIDENTIAL",
        },
    )
    assert db.get_tenant_template_defaults(APEX_TENANT_ID) is None

    # get_tenant_shared_defaults("tenant-fieldit-apex-field") falls back to bare slug
    legacy_shared = doc_helpers.get_tenant_shared_defaults(APEX_TENANT_ID)
    assert legacy_shared["issuer_line"] == "Legacy Bare Apex LLC"
    assert legacy_shared["payment_terms"] == "Net 15 Legacy"

    # Unrelated tenants NEVER receive apex-field's legacy bare-slug row
    assert doc_helpers.get_tenant_shared_defaults("tenant-fieldit-other-field") == {}
    assert doc_helpers.get_tenant_shared_defaults("tenant-alpha") == {}

    # GET /api/tenant/template-defaults returns the legacy row under canonical tenant_id
    code, get_resp = _http_json(
        base_url,
        "GET",
        f"/api/tenant/template-defaults?tenant_id={APEX_SLUG}",
        headers=apex_auth,
    )
    assert code == 200, get_resp
    assert get_resp["tenant_id"] == APEX_TENANT_ID
    assert get_resp["configured"] is True
    assert get_resp["shared_defaults"]["issuer_line"] == "Legacy Bare Apex LLC"

    # Canonical write supersedes legacy bare-slug row on all subsequent reads
    code, put_resp = _http_json(
        base_url,
        "PUT",
        f"/api/tenant/template-defaults?tenant_id={APEX_SLUG}",
        headers=apex_auth,
        payload={
            "tenant_id": APEX_SLUG,
            "enabled_templates": ["letterhead", "quote_sow"],
            "shared_defaults": {
                "issuer_line": "Canonical Apex Systems LLC",
                "signatory_name": "Canonical Signer",
                "signatory_title": "Chief Engineer",
                "payment_terms": "Net 30 Canonical",
                "default_classification": "CLIENT-ISOLATED",
            },
        },
    )
    assert code == 200, put_resp
    assert put_resp["shared_defaults"]["issuer_line"] == "Canonical Apex Systems LLC"

    updated_shared = doc_helpers.get_tenant_shared_defaults(APEX_TENANT_ID)
    assert updated_shared["issuer_line"] == "Canonical Apex Systems LLC"
    assert updated_shared["payment_terms"] == "Net 30 Canonical"

    code, get_after = _http_json(
        base_url,
        "GET",
        f"/api/tenant/template-defaults?tenant_id={APEX_SLUG}",
        headers=apex_auth,
    )
    assert code == 200, get_after
    assert get_after["shared_defaults"]["issuer_line"] == "Canonical Apex Systems LLC"


# ---------------------------------------------------------------------------
# 4. Unified merge precedence across preview, batch print-pack, lifecycle, dynamic
# ---------------------------------------------------------------------------


def test_unified_merge_precedence_and_parent_scrub_across_all_compile_paths(
    isolated_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _ = isolated_env
    calls = _install_fake_typst(monkeypatch)

    db.ensure_tenant(APEX_TENANT_ID, "Apex Field Systems")
    db.upsert_subscription(APEX_TENANT_ID, plan_id="fieldit_pro", status="active", provisioned=True)
    db.upsert_tenant_brand(APEX_SLUG, {**APEX_BRAND, "tenant_id": APEX_TENANT_ID})

    # Layer 2: __shared__ defaults stored under canonical tenant-fieldit-apex-field
    db.upsert_tenant_template_defaults(
        APEX_TENANT_ID,
        ["quote_sow", "print_pack_datasheet", "qa_audit_certificate"],
        {
            "issuer_line": "Apex Shared Issuer LLC",
            "signatory_name": "Shared Signer",
            "signatory_title": "VP Field Ops",
            "payment_terms": "Net 30 Shared",
            "default_classification": "CONFIDENTIAL",
        },
    )

    # Layer 3: per-template defaults overriding specific __shared__ fields
    db.upsert_tenant_template_default(
        APEX_TENANT_ID,
        "quote_sow",
        {
            "payment_terms": "Net 45 Per-Template",
            "valid_until": "Valid 60 Days Per-Template",
        },
        enabled=True,
    )
    db.upsert_tenant_template_default(
        APEX_TENANT_ID,
        "print_pack_datasheet",
        {
            "classification": "PER-TEMPLATE-CLASS",
            "doc_label": "APEX FIELD DATASHEET",
        },
        enabled=True,
    )
    db.upsert_tenant_template_default(
        APEX_TENANT_ID,
        "qa_audit_certificate",
        {
            "classification": "QA-PER-TEMPLATE",
            "auditor": {"role": "Lead Per-Template Auditor"},
        },
        enabled=True,
    )

    # 4a. compile_template_preview (example/base < __shared__ < per-template < explicit + parent scrub)
    calls.clear()
    preview_res = template_schemas.compile_template_preview(
        "quote_sow",
        payload_overrides={
            "classification": "WHITE-LABEL TENANT",
            "subtitle": "SpatialOps Parent Leak Test",
        },
        entity="it_whitelabel",
        white_label=True,
        tenant_id=APEX_TENANT_ID,
        tenant_slug=APEX_SLUG,
    )
    assert preview_res["status"] == "PASS"
    assert len(calls) == 1
    p_preview = calls[0]["payload"]
    # From example/base:
    assert p_preview["title"] == "Commercial Quote & Statement of Work"
    # From __shared__ (overriding example/base):
    assert p_preview["provider_rep"] == "Shared Signer, VP Field Ops"
    assert p_preview["issuer_line"] == "Apex Shared Issuer LLC"
    # From per-template (overriding __shared__ and example/base):
    assert p_preview["payment_terms"] == "Net 45 Per-Template"
    assert p_preview["valid_until"] == "Valid 60 Days Per-Template"
    # From explicit request override (overriding all):
    assert p_preview["classification"] == "WHITE-LABEL TENANT"
    # Strict white-label parent-mark scrubbing preserved:
    assert "spatialops" not in json.dumps(p_preview).lower()

    # 4b. compile_print_pack (direct) & POST /api/print-pack/batch
    calls.clear()
    direct_pp_pdf = str(tmp_path / "direct_datasheet.pdf")
    direct_pp_res = print_pack.compile_print_pack(
        "datasheet",
        {"title": "Direct Datasheet Title", "subtitle": "SpatialOps Direct Check"},
        direct_pp_pdf,
        entity="it_whitelabel",
        white_label=True,
        tenant_id=APEX_TENANT_ID,
        tenant_slug=APEX_SLUG,
    )
    assert direct_pp_res["status"] == "PASS"
    assert len(calls) == 1
    p_direct = calls[0]["payload"]
    assert p_direct["issuer_line"] == "Apex Shared Issuer LLC"
    assert p_direct["payment_terms"] == "Net 30 Shared"
    assert p_direct["classification"] == "PER-TEMPLATE-CLASS"
    assert p_direct["doc_label"] == "APEX FIELD DATASHEET"
    assert p_direct["title"] == "Direct Datasheet Title"
    assert "spatialops" not in json.dumps(p_direct).lower()

    apex_key = db.create_tenant_api_key(
        APEX_TENANT_ID,
        role="tenant_operator",
        allowed_avenues=["FieldIT", "it_whitelabel"],
        label="apex-op",
    )["api_key"]
    calls.clear()
    code, batch_resp = _http_json(
        base_url,
        "POST",
        "/api/print-pack/batch",
        headers={"Authorization": f"Bearer {apex_key}"},
        payload={
            "entity": "it_whitelabel",
            "tenant_slug": APEX_SLUG,
            "white_label": True,
            "items": [
                {
                    "template": "datasheet",
                    "payload": {
                        "title": "Explicit Datasheet Title",
                        "subtitle": "Contains SpatialOps and Defiant Fungi",
                    },
                }
            ],
        },
    )
    assert code == 200, batch_resp
    assert len(calls) == 1
    p_batch = calls[0]["payload"]
    # From __shared__:
    assert p_batch["issuer_line"] == "Apex Shared Issuer LLC"
    assert p_batch["payment_terms"] == "Net 30 Shared"
    assert p_batch["signatory_name"] == "Shared Signer"
    # From per-template (overriding __shared__ classification):
    assert p_batch["classification"] == "PER-TEMPLATE-CLASS"
    assert p_batch["doc_label"] == "APEX FIELD DATASHEET"
    # From explicit override:
    assert p_batch["title"] == "Explicit Datasheet Title"
    # Strict white-label parent-mark scrubbing preserved:
    assert "spatialops" not in json.dumps(p_batch).lower()
    assert "defiant fungi" not in json.dumps(p_batch).lower()

    # 4c. compile_lifecycle_template (doc_helpers)
    calls.clear()
    lc_pdf = str(tmp_path / "lifecycle_quote.pdf")
    lc_res = doc_helpers.compile_lifecycle_template(
        "quote_sow",
        lc_pdf,
        entity="it_whitelabel",
        white_label=True,
        tenant_id=APEX_TENANT_ID,
        tenant_slug=APEX_SLUG,
        payload={
            "classification": "LIFECYCLE-EXPLICIT",
            "subtitle": "SpatialOps Lifecycle Test",
        },
    )
    assert lc_res["status"] == "PASS"
    assert len(calls) == 1
    p_lc = calls[0]["payload"]
    assert p_lc["provider_rep"] == "Shared Signer, VP Field Ops"
    assert p_lc["issuer_line"] == "Apex Shared Issuer LLC"
    assert p_lc["payment_terms"] == "Net 45 Per-Template"
    assert p_lc["valid_until"] == "Valid 60 Days Per-Template"
    assert p_lc["classification"] == "LIFECYCLE-EXPLICIT"
    assert "spatialops" not in json.dumps(p_lc).lower()

    # 4d. compile_dynamic_template (branding)
    calls.clear()
    dyn_pdf = str(tmp_path / "dynamic_qa.pdf")
    dyn_res = branding.compile_dynamic_template(
        "qa_audit_certificate",
        dyn_pdf,
        entity="it_whitelabel",
        white_label=True,
        tenant_id=APEX_TENANT_ID,
        tenant_slug=APEX_SLUG,
        payload={
            "status": "VERIFIED",
            "notes": "SLCreations Parent Check",
        },
    )
    assert dyn_res["status"] == "PASS"
    assert len(calls) == 1
    p_dyn = calls[0]["payload"]
    # From __shared__ (nested auditor.name merged with per-template auditor.role):
    assert p_dyn["issuer_line"] == "Apex Shared Issuer LLC"
    assert p_dyn["auditor"]["name"] == "Shared Signer"
    # From per-template (overriding __shared__ classification and auditor.role):
    assert p_dyn["auditor"]["role"] == "Lead Per-Template Auditor"
    assert p_dyn["classification"] == "QA-PER-TEMPLATE"
    # From explicit override:
    assert p_dyn["status"] == "VERIFIED"
    # Strict white-label parent-mark scrubbing preserved:
    assert "slcreations" not in json.dumps(p_dyn).lower()


# ---------------------------------------------------------------------------
# 5. Branding Studio JS: slug switch & draft restore reload both defaults APIs
# ---------------------------------------------------------------------------


def test_branding_ui_slug_switch_and_draft_restore_reload_both_defaults() -> None:
    src = BRANDING_UI_JS_PATH.read_text(encoding="utf-8")

    # Static check: scheduleGenerativeStatusReload clears stale per-template defaults & reloads both
    idx_sched = src.index("function scheduleGenerativeStatusReload()")
    sched_block = src[idx_sched : idx_sched + 900]
    assert "state.savedTemplateDefaults = {};" in sched_block
    assert "loadTemplateDefaults(state.slug);" in sched_block
    assert "loadSavedTemplateDefaults();" in sched_block

    # Static check: all draft-restore / init branches pair loadTemplateDefaults with loadSavedTemplateDefaults
    idx_init = src.index("function init()")
    init_block = src[idx_init:]
    assert init_block.count("loadTemplateDefaults(") == 4
    assert init_block.count("loadSavedTemplateDefaults();") == 4

    # Node runtime check: slug input switch clears stale per-template defaults and fetches both endpoints
    node_script = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');

const fetchedUrls = [];
const timers = [];
const listeners = {};

function makeEl(id, val) {
  return {
    id,
    value: val || '',
    checked: false,
    hidden: false,
    disabled: false,
    textContent: '',
    innerHTML: '',
    className: '',
    dataset: {},
    style: { setProperty() {}, removeProperty() {} },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    setAttribute() {},
    getAttribute() { return ''; },
    removeAttribute() {},
    appendChild() {},
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener(ev, fn) {
      listeners[id + ':' + ev] = listeners[id + ':' + ev] || [];
      listeners[id + ':' + ev].push(fn);
    },
  };
}

const byId = {
  'input-slug': makeEl('input-slug', 'alpha-tenant'),
};

const document = {
  readyState: 'complete',
  getElementById(id) {
    if (!byId[id]) byId[id] = makeEl(id, '');
    return byId[id];
  },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  createElement(tag) { return makeEl(tag, ''); },
  addEventListener() {},
};

const windowObj = {
  location: { search: '', href: 'http://localhost/branding.html', origin: 'http://localhost' },
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  FlightDeckBranding: {
    getActiveTenantSlug() { return ''; },
    setActiveTenantSlug() {},
    loadLocalDraft() {
      return {
        slug: 'draft-tenant',
        currentStep: 4,
        identity: { brand_name: 'Draft Tenant' },
        theme: {},
        schemas: {},
      };
    },
    saveLocalDraft() {},
    clearLocalDraft() {},
    containsParentBrand() { return false; },
    normalizeHex(v, fb) { return v || fb || '#000000'; },
    contrastRatio() { return 7; },
  },
  FlightDeckApi: {
    apiFetch(url) {
      fetchedUrls.push(String(url));
      if (String(url).startsWith('/api/branding/presets')) {
        return Promise.resolve({ ok: true, data: { presets: [] } });
      }
      if (String(url).startsWith('/api/templates/defaults')) {
        return Promise.resolve({ ok: true, data: { defaults: { quote_sow: { enabled: true, defaults: {} } } } });
      }
      if (String(url).startsWith('/api/tenant/template-defaults')) {
        return Promise.resolve({ ok: true, data: { enabled_templates: [], shared_defaults: {} } });
      }
      return Promise.resolve({ ok: true, data: {} });
    },
  },
  setTimeout(fn) { timers.push(fn); return timers.length; },
  clearTimeout() {},
  URL: { createObjectURL() { return 'blob:x'; }, revokeObjectURL() {} },
};

const sandbox = {
  window: windowObj,
  document,
  console,
  apiFetch: windowObj.FlightDeckApi.apiFetch,
  URLSearchParams,
  setTimeout: windowObj.setTimeout,
  clearTimeout: windowObj.clearTimeout,
  Promise,
  Set,
  Map,
  JSON,
  encodeURIComponent,
  Math,
  Date,
  Object,
  Array,
  String,
  Number,
  Boolean,
  RegExp,
};

vm.runInNewContext(src, sandbox, { filename: 'flightdeck-branding-ui.js' });

(async () => {
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  const afterInit = fetchedUrls.slice();

  // Simulate user changing tenant slug input to a new tenant
  fetchedUrls.length = 0;
  timers.length = 0;
  byId['input-slug'].value = 'apex-field';
  for (const fn of (listeners['input-slug:input'] || [])) {
    fn({ target: byId['input-slug'] });
  }
  while (timers.length) {
    const fn = timers.shift();
    fn();
  }
  await new Promise((r) => setImmediate(r));
  const afterSlugSwitch = fetchedUrls.slice();

  console.log(JSON.stringify({ afterInit, afterSlugSwitch }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", node_script, str(BRANDING_UI_JS_PATH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    result = json.loads(proc.stdout.strip().splitlines()[-1])

    # Draft restore in init reloads both shared and per-template defaults for draft-tenant
    assert any(u.startswith("/api/tenant/template-defaults?tenant_id=draft-tenant") for u in result["afterInit"])
    assert any(u.startswith("/api/templates/defaults?tenant_slug=draft-tenant") for u in result["afterInit"])

    # Slug switch reloads both shared and per-template defaults for apex-field
    assert any(u.startswith("/api/tenant/template-defaults?tenant_id=apex-field") for u in result["afterSlugSwitch"])
    assert any(u.startswith("/api/templates/defaults?tenant_slug=apex-field") for u in result["afterSlugSwitch"])


# ---------------------------------------------------------------------------
# 6. White-label tenant-default isolation & slug-first precedence regressions
# ---------------------------------------------------------------------------


INTERNAL_LEAK_SENTINELS = (
    "INTERNAL-LEAK-ISSUER",
    "Internal Leak Signer",
    "Internal Leak Officer",
    "Net 99 INTERNAL-LEAK",
    "INTERNAL-LEAK-CLASS",
    "INTERNAL-LEAK-SITE",
    "INTERNAL-LEAK-VALID",
    "INTERNAL-LEAK-ROLE",
)


def _seed_internal_leak_defaults() -> None:
    """Seed spatialops-internal and DEFAULT_TENANT_ID with distinctive defaults to detect any leak."""
    for internal_tid in {db.DEFAULT_TENANT_ID, "spatialops-internal"}:
        db.upsert_tenant_template_defaults(
            internal_tid,
            ["letterhead", "quote_sow", "field_runsheet", "qa_audit_certificate", "print_pack_cards"],
            {
                "issuer_line": "INTERNAL-LEAK-ISSUER LLC",
                "signatory_name": "Internal Leak Signer",
                "signatory_title": "Internal Leak Officer",
                "payment_terms": "Net 99 INTERNAL-LEAK",
                "default_classification": "RESTRICTED",
            },
        )
        db.upsert_tenant_template_default(
            internal_tid,
            "field_runsheet",
            {
                "site_name": "INTERNAL-LEAK-SITE",
                "classification": "RESTRICTED",
            },
            enabled=True,
        )
        db.upsert_tenant_template_default(
            internal_tid,
            "quote_sow",
            {
                "payment_terms": "Net 99 INTERNAL-LEAK",
                "valid_until": "INTERNAL-LEAK-VALID",
            },
            enabled=True,
        )
        db.upsert_tenant_template_default(
            internal_tid,
            "print_pack_cards",
            {
                "person_name": "Internal Leak Signer",
                "person_title": "Internal Leak Officer",
                "classification": "RESTRICTED",
            },
            enabled=True,
        )
        db.upsert_tenant_template_default(
            internal_tid,
            "qa_audit_certificate",
            {
                "classification": "RESTRICTED",
                "auditor": {"name": "Internal Leak Signer", "role": "INTERNAL-LEAK-ROLE"},
            },
            enabled=True,
        )
        db.upsert_tenant_template_default(
            internal_tid,
            "letterhead",
            {
                "classification": "RESTRICTED",
                "sender": {
                    "name": "Internal Leak Signer",
                    "title": "Internal Leak Officer",
                    "organization": "INTERNAL-LEAK-ISSUER LLC",
                },
            },
            enabled=True,
        )


def _assert_no_internal_leak(payload: dict[str, Any], *, context: str) -> None:
    dumped = json.dumps(payload, sort_keys=True)
    for sentinel in INTERNAL_LEAK_SENTINELS:
        assert sentinel not in dumped, f"Leaked {sentinel!r} in {context}: {dumped}"


def test_candidate_tenant_default_ids_whitelabel_blocks_internal_defaults() -> None:
    assert doc_helpers._candidate_tenant_default_ids(
        "spatialops-internal", "acme", white_label=True
    ) == ["tenant-fieldit-acme", "acme"]
    assert doc_helpers._candidate_tenant_default_ids(
        "spatialops-internal", None, white_label=True
    ) == []
    assert doc_helpers._candidate_tenant_default_ids(
        db.DEFAULT_TENANT_ID, None, white_label=True
    ) == []
    # Non-white-label preserves internal default resolution
    assert doc_helpers._candidate_tenant_default_ids(
        "spatialops-internal", None, white_label=False
    ) == ["spatialops-internal"]
    assert doc_helpers._candidate_tenant_default_ids(
        "acme", "spatialops-internal", white_label=False
    ) == ["tenant-fieldit-acme", "acme"]


def test_four_compile_entrypoints_zero_internal_leak_under_admin_session(
    isolated_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _install_fake_typst(monkeypatch)
    _seed_internal_leak_defaults()

    db.ensure_tenant(APEX_TENANT_ID, "Apex Field Systems")
    db.upsert_subscription(APEX_TENANT_ID, plan_id="fieldit_pro", status="active", provisioned=True)
    db.upsert_tenant_brand(APEX_SLUG, {**APEX_BRAND, "tenant_id": APEX_TENANT_ID})

    # Seed ONLY partial shared defaults for Apex (leaving signatory_name/title & payment_terms blank)
    db.upsert_tenant_template_defaults(
        APEX_TENANT_ID,
        ["quote_sow", "field_runsheet", "print_pack_cards", "qa_audit_certificate"],
        {
            "issuer_line": "Apex Partial Issuer LLC",
            "default_classification": "CLIENT-ISOLATED",
        },
    )
    db.upsert_tenant_template_default(
        APEX_TENANT_ID,
        "field_runsheet",
        {"site_name": "Apex Isolated Site"},
        enabled=True,
    )

    # 1. compile_dynamic_template with tenant_id="spatialops-internal", tenant_slug=APEX_SLUG, white_label=True
    calls.clear()
    dyn_pdf_1 = str(tmp_path / "wl_dynamic_1.pdf")
    dyn_pdf_2 = str(tmp_path / "wl_dynamic_2.pdf")
    dyn_res_1 = branding.compile_dynamic_template(
        "field_runsheet",
        dyn_pdf_1,
        entity="it_whitelabel",
        white_label=True,
        tenant_id="spatialops-internal",
        tenant_slug=APEX_SLUG,
        creation_timestamp=1700000000,
        payload={"dispatch_title": "Apex Cutover"},
    )
    dyn_res_2 = branding.compile_dynamic_template(
        "field_runsheet",
        dyn_pdf_2,
        entity="it_whitelabel",
        white_label=True,
        tenant_id="spatialops-internal",
        tenant_slug=APEX_SLUG,
        creation_timestamp=1700000000,
        payload={"dispatch_title": "Apex Cutover"},
    )
    assert dyn_res_1["status"] == "PASS"
    assert dyn_res_1["pdf_sha256"] == dyn_res_2["pdf_sha256"]
    p_dyn = calls[0]["payload"]
    assert p_dyn["issuer_line"] == "Apex Partial Issuer LLC"
    assert p_dyn["site_name"] == "Apex Isolated Site"
    assert "signatory_name" not in p_dyn
    assert "payment_terms" not in p_dyn
    _assert_no_internal_leak(p_dyn, context="compile_dynamic_template")

    # 2. compile_lifecycle_template with tenant_id="spatialops-internal", tenant_slug=APEX_SLUG, white_label=True
    calls.clear()
    lc_pdf = str(tmp_path / "wl_lifecycle_quote.pdf")
    lc_res = doc_helpers.compile_lifecycle_template(
        "quote_sow",
        lc_pdf,
        entity="it_whitelabel",
        white_label=True,
        tenant_id="spatialops-internal",
        tenant_slug=APEX_SLUG,
        creation_timestamp_override=1700000000,
        payload={"title": "Apex Quote"},
    )
    assert lc_res["status"] == "PASS"
    p_lc = calls[0]["payload"]
    assert p_lc["issuer_line"] == "Apex Partial Issuer LLC"
    assert p_lc["classification"] == "CLIENT-ISOLATED"
    assert "provider_rep" not in p_lc
    assert "payment_terms" not in p_lc
    _assert_no_internal_leak(p_lc, context="compile_lifecycle_template")

    # 3. compile_print_pack with tenant_id="spatialops-internal", tenant_slug=APEX_SLUG, white_label=True
    calls.clear()
    pp_pdf = str(tmp_path / "wl_cards.pdf")
    pp_res = print_pack.compile_print_pack(
        "cards",
        {"tagline": "Apex Field Cards"},
        pp_pdf,
        entity="it_whitelabel",
        white_label=True,
        tenant_id="spatialops-internal",
        tenant_slug=APEX_SLUG,
        creation_timestamp=1700000000,
    )
    assert pp_res["status"] == "PASS"
    p_pp = calls[0]["payload"]
    assert p_pp["issuer_line"] == "Apex Partial Issuer LLC"
    assert p_pp["classification"] == "CLIENT-ISOLATED"
    assert "person_name" not in p_pp
    _assert_no_internal_leak(p_pp, context="compile_print_pack")

    # 4. compile_template_preview with tenant_id="spatialops-internal", tenant_slug=APEX_SLUG, white_label=True
    calls.clear()
    prev_res = template_schemas.compile_template_preview(
        "quote_sow",
        payload_overrides={},
        entity="it_whitelabel",
        white_label=True,
        tenant_id="spatialops-internal",
        tenant_slug=APEX_SLUG,
        creation_timestamp=1700000000,
    )
    assert prev_res["status"] == "PASS"
    p_prev = calls[0]["payload"]
    assert p_prev["issuer_line"] == "Apex Partial Issuer LLC"
    assert p_prev["classification"] == "CLIENT-ISOLATED"
    _assert_no_internal_leak(p_prev, context="compile_template_preview")

    # 5. Non-white-label (white_label=False) internal run STILL loads spatialops-internal defaults
    calls.clear()
    int_pdf = str(tmp_path / "internal_quote.pdf")
    int_res = doc_helpers.compile_lifecycle_template(
        "quote_sow",
        int_pdf,
        entity="SpatialOps",
        white_label=False,
        tenant_id="spatialops-internal",
        tenant_slug=None,
        creation_timestamp_override=1700000000,
        payload={"title": "Internal Quote"},
    )
    assert int_res["status"] == "PASS"
    p_int = calls[0]["payload"]
    assert p_int["issuer_line"] == "INTERNAL-LEAK-ISSUER LLC"
    assert p_int["payment_terms"] == "Net 99 INTERNAL-LEAK"
    assert p_int["valid_until"] == "INTERNAL-LEAK-VALID"


def test_http_routes_letterhead_quotesow_and_omitted_payload_compile_isolation(
    isolated_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_url, _ = isolated_env
    calls = _install_fake_typst(monkeypatch)
    monkeypatch.setenv("FLIGHTDECK_API_TOKEN", "admin-secret-token")
    admin_tid = "spatialops-internal"
    admin_hdr = {
        "Authorization": "Bearer admin-secret-token",
        "X-Tenant-Id": admin_tid,
    }

    _seed_internal_leak_defaults()

    db.ensure_tenant(admin_tid, "SpatialOps Internal")
    db.upsert_subscription(admin_tid, plan_id="fieldit_pro", status="active", provisioned=True)
    db.ensure_tenant(APEX_TENANT_ID, "Apex Field Systems")
    db.upsert_subscription(APEX_TENANT_ID, plan_id="fieldit_pro", status="active", provisioned=True)
    db.upsert_tenant_brand(APEX_SLUG, {**APEX_BRAND, "tenant_id": APEX_TENANT_ID})

    # Seed partial shared defaults for Apex (intentionally leaving signatory_name/title & payment_terms blank)
    db.upsert_tenant_template_defaults(
        APEX_TENANT_ID,
        ["letterhead", "quote_sow", "field_runsheet"],
        {
            "issuer_line": "Apex Route Issuer LLC",
            "default_classification": "CLIENT-ISOLATED",
        },
    )

    # Create a matter in admin's session tenant (spatialops-internal) for route testing
    mid = "MAT-20261230-901"
    db.create_matter(
        admin_tid,
        mid,
        entity="it_whitelabel",
        isolated=True,
        nickname="Apex Route Client",
    )

    # A. POST /api/templates/letterhead/compile as admin for white-label tenant with partial defaults
    calls.clear()
    code, lh_resp = _http_json(
        base_url,
        "POST",
        "/api/templates/letterhead/compile",
        headers=admin_hdr,
        payload={
            "entity": "it_whitelabel",
            "tenant_slug": APEX_SLUG,
            "white_label": True,
            "subject": "Apex Isolated Letter",
            "body_paragraphs": ["Zero internal defaults should appear here."],
            "recipient": {"name": "Alex Rivera", "organization": "Client Corp"},
            "sender": {"name": "Jordan Apex"},
        },
    )
    assert code == 200, lh_resp
    assert len(calls) == 1
    p_lh = calls[0]["payload"]
    assert p_lh["sender"]["organization"] == "Apex Route Issuer LLC"
    assert p_lh["sender"]["name"] == "Jordan Apex"
    assert not p_lh["sender"].get("title")
    _assert_no_internal_leak(p_lh, context="POST /api/templates/letterhead/compile")

    # B. POST /api/stage03m1/quote_sow as admin for white-label tenant with partial defaults
    calls.clear()
    code, qs_resp = _http_json(
        base_url,
        "POST",
        "/api/stage03m1/quote_sow",
        headers=admin_hdr,
        payload={
            "matter_id": mid,
            "entity": "it_whitelabel",
            "tenant_slug": APEX_SLUG,
            "white_label": True,
            "title": "Apex Isolated Quote",
        },
    )
    assert code == 200, qs_resp
    assert len(calls) == 1
    p_qs = calls[0]["payload"]
    assert p_qs["issuer_line"] == "Apex Route Issuer LLC"
    assert p_qs["classification"] == "CLIENT-ISOLATED"
    _assert_no_internal_leak(p_qs, context="POST /api/stage03m1/quote_sow")

    # C. POST /api/templates/compile with omitted payload & payload_file:
    # C1. Valid canonical tenant-fieldit-<slug> defaults load cleanly with zero internal leak
    valid_runsheet = json.loads(
        (REPO_ROOT / "templates" / "examples" / "field_runsheet.json").read_text(encoding="utf-8")
    )
    valid_runsheet["site_name"] = "Apex Canonical Omitted-Payload Site"
    db.upsert_tenant_template_default(
        APEX_TENANT_ID,
        "field_runsheet",
        valid_runsheet,
        enabled=True,
    )
    calls.clear()
    code, dyn_valid_resp = _http_json(
        base_url,
        "POST",
        "/api/templates/compile",
        headers=admin_hdr,
        payload={
            "matter_id": mid,
            "template": "field_runsheet",
            "entity": "it_whitelabel",
            "tenant_slug": APEX_SLUG,
            "white_label": True,
        },
    )
    assert code == 200, dyn_valid_resp
    assert len(calls) == 1
    p_dyn_valid = calls[0]["payload"]
    assert p_dyn_valid["site_name"] == "Apex Canonical Omitted-Payload Site"
    assert p_dyn_valid["issuer_line"] == "Apex Route Issuer LLC"
    _assert_no_internal_leak(p_dyn_valid, context="POST /api/templates/compile (omitted valid)")

    # C2. Invalid canonical tenant-fieldit-<slug> defaults return HTTP 422 schema_validation_failed
    db.upsert_tenant_template_default(
        APEX_TENANT_ID,
        "field_runsheet",
        {"contacts": "not-an-array-violates-draft07-schema"},
        enabled=True,
    )
    calls.clear()
    code, dyn_invalid_resp = _http_json(
        base_url,
        "POST",
        "/api/templates/compile",
        headers=admin_hdr,
        payload={
            "matter_id": mid,
            "template": "field_runsheet",
            "entity": "it_whitelabel",
            "tenant_slug": APEX_SLUG,
            "white_label": True,
        },
    )
    assert code == 422, dyn_invalid_resp
    assert dyn_invalid_resp["error"] == "schema_validation_failed"
    assert dyn_invalid_resp["template"] == "field_runsheet"
    assert dyn_invalid_resp.get("errors")
    assert len(calls) == 0

    # C3. White-label tenant with NO saved defaults falls back to built-in default-data (no internal leak)
    empty_slug = "nova-empty"
    empty_tid = f"{db.FIELDIT_TENANT_ID_PREFIX}{empty_slug}"
    db.ensure_tenant(empty_tid, "Nova Empty Systems")
    db.upsert_subscription(empty_tid, plan_id="fieldit_pro", status="active", provisioned=True)
    db.upsert_tenant_brand(empty_slug, {**APEX_BRAND, "display_name": "Nova Empty Systems", "tenant_id": empty_tid})
    calls.clear()
    code, dyn_empty_resp = _http_json(
        base_url,
        "POST",
        "/api/templates/compile",
        headers=admin_hdr,
        payload={
            "matter_id": mid,
            "template": "field_runsheet",
            "entity": "it_whitelabel",
            "tenant_slug": empty_slug,
            "white_label": True,
        },
    )
    assert code == 200, dyn_empty_resp
    assert len(calls) == 1
    assert "payload" not in calls[0]["inputs"]
    assert "payload_file" not in calls[0]["inputs"]
    assert calls[0]["payload"] == {}

