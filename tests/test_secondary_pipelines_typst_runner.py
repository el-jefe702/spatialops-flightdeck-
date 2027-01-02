"""Tests verifying all secondary Typst pipelines route through typst_runner.compile_typst."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.typst_container

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import branding  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import print_pack  # noqa: E402
import routes_stage02c_04  # noqa: E402
import template_schemas  # noqa: E402
import typst_runner  # noqa: E402

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _FakeHandler:
    def __init__(
        self,
        path: str = "/",
        *,
        headers: dict[str, str] | None = None,
        tenant_id: str | None = None,
        principal: Any | None = None,
    ) -> None:
        self.path = path
        self.headers = dict(headers or {})
        if tenant_id is not None:
            self.tenant_id = tenant_id
        if principal is not None:
            self.auth_principal = principal
        self.status_code: int | None = None
        self.payload: dict[str, Any] = {}

    def _send_json(self, code: int, payload: dict[str, Any], send_body: bool = True) -> None:
        self.status_code = code
        self.payload = payload


def _init_temp_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _install_mock_typst(
    monkeypatch: pytest.MonkeyPatch,
    *,
    version_out: str = "typst 0.15.1\n",
    compile_stderr: str = "",
    compile_rc: int = 0,
    on_compile: Any | None = None,
) -> list[list[str]]:
    recorded: list[list[str]] = []

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout=version_out, stderr="")
        recorded.append(list(cmd))
        if on_compile is not None:
            on_compile(cmd)
        if compile_rc == 0:
            ts_idx = cmd.index("--creation-timestamp")
            inputs = [cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i] == "--input"]
            digest = hashlib.sha256(
                (cmd[ts_idx + 1] + "|" + "|".join(inputs)).encode("utf-8")
            ).digest()
            Path(cmd[-1]).write_bytes(b"%PDF-1.4\n" + digest)
        return subprocess.CompletedProcess(cmd, compile_rc, stdout="", stderr=compile_stderr)

    monkeypatch.setattr(subprocess, "run", fake_run)
    return recorded


def _seed_tenant_brand_override(data_dir: Path, tenant_id: str) -> Path:
    logo_dir = Path(branding.get_tenant_assets_dir()) / tenant_id
    logo_dir.mkdir(parents=True, exist_ok=True)
    logo_file = logo_dir / "partner_mark.png"
    logo_file.write_bytes(_PNG_1X1)
    db.upsert_tenant_brand(
        tenant_id,
        {
            "entity": "it_whitelabel",
            "display_name": "Acme Field Partner",
            "tagline": "CUSTOM TENANT OPERATIONS",
            "issuer_line": "Acme Field Partner · Ops",
            "logo_path": f"{tenant_id}/partner_mark.png",
            "primary": "#FF5500",
            "background": "#101820",
            "accent": "#112233",
            "panel": "#223344",
            "masthead_text": "#FFFFFF",
            "rule": "#FF5500",
            "muted": "#AABBCC",
            "text": "#111111",
            "font_heading": "Barlow",
            "font_body": "Lora",
            "font_mono": "JetBrains Mono",
            "font_caption": "Lora",
        },
    )
    return logo_file


def _cmd_inputs(cmd: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for idx in range(len(cmd) - 1):
        if cmd[idx] == "--input" and "=" in cmd[idx + 1]:
            k, v = cmd[idx + 1].split("=", 1)
            out[k] = v
    return out


def test_sidecar_meta_path_helper_and_no_staging_string_in_typst_runner() -> None:
    assert typst_runner.sidecar_meta_path("/tmp/foo.pdf") == "/tmp/foo.meta.json"
    assert typst_runner.sidecar_meta_path("/tmp/foo.PDF") == "/tmp/foo.meta.json"
    assert typst_runner.sidecar_meta_path("report.pdf") == "report.meta.json"
    assert typst_runner.sidecar_meta_path("/tmp/noext") == "/tmp/noext.meta.json"

    typst_src = (REPO_ROOT / "backend" / "typst_runner.py").read_text(encoding="utf-8")
    assert "staging" not in typst_src


def test_non_0_15_1_typst_raises_version_error_and_writes_build_log(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_temp_env(monkeypatch, tmp_path)
    _install_mock_typst(monkeypatch, version_out="typst 0.14.0\n")

    # 1. Dynamic template direct call
    dyn_pdf = tmp_path / "dyn.pdf"
    with pytest.raises(typst_runner.TypstVersionError):
        branding.compile_dynamic_template(
            "field_runsheet",
            str(dyn_pdf),
            "FieldIT",
            payload={"site_code": "SLC-01"},
        )
    dyn_log = tmp_path / "dyn_build_log.json"
    assert dyn_log.is_file()
    assert json.loads(dyn_log.read_text(encoding="utf-8"))["typst_version"] == "typst 0.14.0"

    # 2. Lifecycle template direct call
    lc_pdf = tmp_path / "lc.pdf"
    with pytest.raises(typst_runner.TypstVersionError):
        doc_helpers.compile_lifecycle_template(
            "discovery_brief",
            str(lc_pdf),
            entity="SpatialOps",
            payload={"matter_id": "MAT-20261226-001"},
        )
    lc_log = tmp_path / "lc_build_log.json"
    assert lc_log.is_file()
    assert json.loads(lc_log.read_text(encoding="utf-8"))["typst_version"] == "typst 0.14.0"

    # 3. Print pack direct call
    pp_pdf = tmp_path / "pp.pdf"
    with pytest.raises(typst_runner.TypstVersionError):
        print_pack.compile_print_pack(
            "datasheet",
            {"output_mode": "digital"},
            str(pp_pdf),
            entity="SpatialOps",
        )
    pp_log = tmp_path / "pp_build_log.json"
    assert pp_log.is_file()
    assert json.loads(pp_log.read_text(encoding="utf-8"))["typst_version"] == "typst 0.14.0"

    # 4. Letterhead HTTP route -> structured TypstError payload + build log
    h_lh = _FakeHandler("/api/templates/letterhead/compile", headers={"X-Tenant-Id": "internal"})
    routes_stage02c_04.handle_post_stage02c_04(
        h_lh,
        "/api/templates/letterhead/compile",
        {"entity": "SpatialOps", "subject": "Version Guard"},
    )
    assert h_lh.status_code == 500
    assert h_lh.payload["status"] == "ERROR"
    assert h_lh.payload["typst_version"] == "typst 0.14.0"
    assert h_lh.payload["build_log"].endswith("_build_log.json")
    lh_log = data_dir / "tenants" / "internal" / "letterheads" / h_lh.payload["build_log"]
    assert lh_log.is_file()

    # 5. Print pack HTTP route -> structured TypstError payload
    h_pp = _FakeHandler("/api/print-pack/compile", headers={"X-Tenant-Id": "internal"})
    print_pack.handle_post_print_pack(
        h_pp,
        "/api/print-pack/compile",
        {"template": "datasheet", "entity": "SpatialOps"},
    )
    assert h_pp.status_code == 500
    assert h_pp.payload["status"] == "ERROR"
    assert h_pp.payload["typst_version"] == "typst 0.14.0"
    assert h_pp.payload["build_log"].endswith("_build_log.json")


def test_strict_warnings_fails_all_six_pipelines(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    monkeypatch.setenv("TYPST_STRICT_WARNINGS", "1")
    _install_mock_typst(monkeypatch, compile_stderr="warning: unknown font family: MissingFont\n")

    mid = "MAT-20261226-401"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="Strict Warn Matter")
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "pricing_tier": "PILOT_ZERO",
            "gates": {"01": "PASS", "02": "FILES_PRODUCED", "02c": "PASS", "03-m1": "PILOT_ZERO"},
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )

    # 1. Dynamic template
    with pytest.raises(typst_runner.TypstCompileError):
        branding.compile_dynamic_template(
            "field_runsheet",
            str(tmp_path / "strict_dyn.pdf"),
            "FieldIT",
            payload={"site_code": "SLC-02"},
        )

    # 2. Lifecycle template
    with pytest.raises(typst_runner.TypstCompileError):
        doc_helpers.compile_lifecycle_template(
            "discovery_brief",
            str(tmp_path / "strict_lc.pdf"),
            entity="SpatialOps",
            payload={"matter_id": mid},
        )

    # 3. Print pack
    with pytest.raises(typst_runner.TypstCompileError):
        print_pack.compile_print_pack(
            "datasheet",
            {"output_mode": "digital"},
            str(tmp_path / "strict_pp.pdf"),
            entity="SpatialOps",
        )

    # 4. Letterhead route
    h_lh = _FakeHandler("/api/templates/letterhead/compile", headers={"X-Tenant-Id": "internal"})
    routes_stage02c_04.handle_post_stage02c_04(
        h_lh,
        "/api/templates/letterhead/compile",
        {"entity": "SpatialOps", "subject": "Warn Test"},
    )
    assert h_lh.status_code == 500
    assert h_lh.payload["warning_count"] == 1

    # 5. Stage 02c route
    h_02c = _FakeHandler("/api/stage02c/compile", headers={"X-Tenant-Id": "internal"})
    routes_stage02c_04.handle_post_stage02c_04(
        h_02c,
        "/api/stage02c/compile",
        {"matter_id": mid},
    )
    assert h_02c.status_code == 500
    assert h_02c.payload["warning_count"] == 1

    # 6. Stage 03-M2 route
    h_03 = _FakeHandler("/api/stage03m2/invoice", headers={"X-Tenant-Id": "internal"})
    routes_stage02c_04.handle_post_stage02c_04(
        h_03,
        "/api/stage03m2/invoice",
        {"matter_id": mid},
    )
    assert h_03.status_code == 500
    assert h_03.payload["warning_count"] == 1


def test_tenant_brands_header_override_propagates_across_all_six_pipelines(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_temp_env(monkeypatch, tmp_path)
    tid = "acme-partner"
    _seed_tenant_brand_override(data_dir, tid)
    recorded = _install_mock_typst(monkeypatch)

    mid = "MAT-20261226-402"
    db.create_matter(tid, mid, entity="FieldIT", nickname="Partner Site Cutover")
    db.update_state(
        tid,
        {
            "matter_id": mid,
            "pricing_tier": "PILOT_ZERO",
            "gates": {"01": "PASS", "02": "FILES_PRODUCED", "02c": "PASS", "03-m1": "PILOT_ZERO"},
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )

    def _assert_last_cmd_has_tenant_brand() -> None:
        inputs = _cmd_inputs(recorded[-1])
        assert inputs["brand_entity"] == "it_whitelabel"
        assert inputs["brand_name"] == "Acme Field Partner"
        assert inputs["brand_primary"] == "#FF5500"
        assert inputs["brand_accent"] == "#112233"
        assert inputs["brand_font_heading"] == "Barlow"
        assert inputs["brand_font_body"] == "Lora"
        assert inputs["brand_logo"].endswith("partner_mark.png")

    headers = {"X-Tenant-Id": tid}

    # 1. Stage 02c (header-only tenant_id, omitted from body)
    h_02c = _FakeHandler("/api/stage02c/compile", headers=headers)
    routes_stage02c_04.handle_post_stage02c_04(h_02c, "/api/stage02c/compile", {"matter_id": mid})
    assert h_02c.status_code == 200, h_02c.payload
    _assert_last_cmd_has_tenant_brand()

    # 2. Stage 03-M2 (header-only tenant_id, omitted from body)
    h_03 = _FakeHandler("/api/stage03m2/invoice", headers=headers)
    routes_stage02c_04.handle_post_stage02c_04(h_03, "/api/stage03m2/invoice", {"matter_id": mid})
    assert h_03.status_code == 200, h_03.payload
    _assert_last_cmd_has_tenant_brand()

    # 3. Letterhead (standalone white_label=True with header-only tenant_id)
    h_lh = _FakeHandler("/api/templates/letterhead/compile", headers=headers)
    routes_stage02c_04.handle_post_stage02c_04(
        h_lh,
        "/api/templates/letterhead/compile",
        {"white_label": True, "subject": "Partner Memo"},
    )
    assert h_lh.status_code == 200, h_lh.payload
    _assert_last_cmd_has_tenant_brand()

    # 4. Dynamic template route (header-only tenant_id)
    h_dyn = _FakeHandler("/api/templates/compile", headers=headers)
    routes_stage02c_04.handle_post_stage02c_04(
        h_dyn,
        "/api/templates/compile",
        {"template": "field_runsheet", "matter_id": mid},
    )
    assert h_dyn.status_code == 200, h_dyn.payload
    assert h_dyn.payload["meta_file"].endswith(".meta.json")
    assert not h_dyn.payload["meta_file"].endswith(".pdf.meta.json")
    _assert_last_cmd_has_tenant_brand()

    # 5. Lifecycle template route (header-only tenant_id)
    h_lc = _FakeHandler("/api/stage01/discovery_brief", headers=headers)
    routes_stage02c_04.handle_post_stage02c_04(
        h_lc,
        "/api/stage01/discovery_brief",
        {"matter_id": mid},
    )
    assert h_lc.status_code == 200, h_lc.payload
    _assert_last_cmd_has_tenant_brand()

    # 6. Print pack route (white_label=True, omitting entity, header-only tenant_id)
    h_pp = _FakeHandler("/api/print-pack/compile", headers=headers)
    print_pack.handle_post_print_pack(
        h_pp,
        "/api/print-pack/compile",
        {"template": "datasheet", "white_label": True},
    )
    assert h_pp.status_code == 200, h_pp.payload
    assert h_pp.payload["brand"] == "it_whitelabel"
    assert h_pp.payload["white_label"] is True
    assert h_pp.payload["meta_file"].endswith(".meta.json")
    assert not h_pp.payload["meta_file"].endswith(".pdf.meta.json")
    _assert_last_cmd_has_tenant_brand()


def test_print_pack_resolve_output_target_and_helpers_tokens(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    h = _FakeHandler("/api/print-pack/compile", headers={"X-Tenant-Id": "acme-partner"})
    target = print_pack._resolve_output_target(
        h,
        {"white_label": True},
    )
    assert target is not None
    out_dir, entity, created_at, tenant_id, tenant_slug = target
    assert tenant_id == "acme-partner"
    assert tenant_slug is None
    assert entity == "it_whitelabel"
    assert created_at is None
    assert os.path.isdir(out_dir)

    # Verify templates/print_pack_helpers.typ does not hardcode drifted colors in resolve_brand()
    helpers_src = (REPO_ROOT / "templates" / "print_pack_helpers.typ").read_text(encoding="utf-8")
    assert "#0284C7" not in helpers_src
    assert 'if is_wl { rgb("#475569") }' not in helpers_src
    assert 'if is_wl { "" } else { brand_logo }' not in helpers_src
    assert "_contains_parent_mark(raw_logo)" in helpers_src


def test_sidecar_canonical_naming_determinism_and_explicit_meta_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    _install_mock_typst(monkeypatch)

    # Dynamic template: canonical <stem>.meta.json + explicit override + determinism
    dyn_pdf = tmp_path / "kit.pdf"
    r1 = branding.compile_dynamic_template(
        "field_runsheet", str(dyn_pdf), "FieldIT", creation_timestamp=1735689600
    )
    r2 = branding.compile_dynamic_template(
        "field_runsheet", str(dyn_pdf), "FieldIT", creation_timestamp=1735689600
    )
    assert r1["meta_file"] == "kit.meta.json"
    assert (tmp_path / "kit.meta.json").is_file()
    assert _SHA256_RE.fullmatch(r1["pdf_sha256"])
    assert r1["pdf_sha256"] == r2["pdf_sha256"]

    custom_meta = tmp_path / "custom_dyn.meta.json"
    r3 = branding.compile_dynamic_template(
        "field_runsheet",
        str(dyn_pdf),
        "FieldIT",
        creation_timestamp=1735689600,
        meta_path=str(custom_meta),
    )
    assert r3["meta_path"] == str(custom_meta)
    assert custom_meta.is_file()

    # Print pack: canonical <stem>.meta.json + explicit override + determinism
    pp_pdf = tmp_path / "sheet.pdf"
    p1 = print_pack.compile_print_pack(
        "datasheet", {"output_mode": "digital"}, str(pp_pdf), entity="SpatialOps", creation_timestamp=0
    )
    p2 = print_pack.compile_print_pack(
        "datasheet", {"output_mode": "digital"}, str(pp_pdf), entity="SpatialOps", creation_timestamp=0
    )
    assert p1["meta_file"] == "sheet.meta.json"
    assert (tmp_path / "sheet.meta.json").is_file()
    assert _SHA256_RE.fullmatch(p1["pdf_sha256"])
    assert p1["pdf_sha256"] == p2["pdf_sha256"]

    custom_pp_meta = tmp_path / "custom_pp.meta.json"
    p3 = print_pack.compile_print_pack(
        "datasheet",
        {"output_mode": "digital"},
        str(pp_pdf),
        entity="SpatialOps",
        creation_timestamp=0,
        meta_path=str(custom_pp_meta),
    )
    assert p3["meta_path"] == str(custom_pp_meta)
    assert custom_pp_meta.is_file()


def test_lifecycle_payload_file_mode_stages_sanitized_payload_json(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_env(monkeypatch, tmp_path)

    raw_payload_path = tmp_path / "raw_dirty.json"
    raw_payload_path.write_text(
        json.dumps(
            {
                "matter_id": "MAT-20261226-403",
                "title": "TODO SpatialOps, LLC Cutover",
                "scope_brief": "PLACEHOLDER /content/drive/secret SLCreations Defiant Fungi",
            }
        ),
        encoding="utf-8",
    )

    staged_contents: list[dict[str, Any]] = []

    def _inspect_staged_payload(cmd: list[str]) -> None:
        root_dir = Path(cmd[cmd.index("--root") + 1])
        inputs = _cmd_inputs(cmd)
        assert inputs.get("payload_file") == "/inputs/payload.json"
        staged_file = root_dir / "inputs" / "payload.json"
        assert staged_file.is_file()
        staged_contents.append(json.loads(staged_file.read_text(encoding="utf-8")))

    _install_mock_typst(monkeypatch, on_compile=_inspect_staged_payload)

    res = doc_helpers.compile_lifecycle_template(
        "discovery_brief",
        str(tmp_path / "lifecycle_pf.pdf"),
        entity="FieldIT",
        white_label=True,
        payload_file=str(raw_payload_path),
        input_mode="payload_file",
    )
    assert res["status"] == "PASS"
    assert len(staged_contents) == 1
    dumped = json.dumps(staged_contents[0]).lower()
    for forbidden in ("todo", "placeholder", "/content/drive/", "spatialops", "slcreations", "defiant fungi"):
        assert forbidden not in dumped, f"Unsanitized token {forbidden!r} leaked into staged payload_file"


def test_stage03m2_whitelabel_invoice_scrubs_client_and_payment_fields(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_temp_env(monkeypatch, tmp_path)
    _install_mock_typst(monkeypatch)

    mid = "MAT-20261226-404"
    db.create_matter("internal", mid, entity="FieldIT-WhiteLabel", nickname="Rack Install")
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "pricing_tier": "PILOT_ZERO",
            "gates": {"01": "PASS", "02": "FILES_PRODUCED", "02c": "PASS", "03-m1": "PILOT_ZERO"},
        },
        allow_quote_approval=True,
        allow_protected_gates=True,
    )

    h = _FakeHandler("/api/stage03m2/invoice", headers={"X-Tenant-Id": "internal"})
    routes_stage02c_04.handle_post_stage02c_04(
        h,
        "/api/stage03m2/invoice",
        {
            "matter_id": mid,
            "payment_terms": "Net 15 payable to SpatialOps, LLC",
            "client_name": "Alex SpatialOps",
            "client_company": "SLCreations Partner Co",
            "client_email": "billing@defiantfungi.example",
            "client_address": "123 Defiant Fungi Way, SpatialOps Park",
        },
    )
    assert h.status_code == 200, h.payload

    tdir = data_dir / "tenants" / "internal"
    inv_typ = (tdir / f"INV-{mid}_v1.1.typ").read_text(encoding="utf-8").lower()
    inv_draft = (tdir / f"INV-{mid}_v1.1_gmail_draft.json").read_text(encoding="utf-8").lower()

    for forbidden in ("spatialops", "slcreations", "defiant fungi"):
        assert forbidden not in inv_typ, f"Parent brand {forbidden!r} leaked into Stage 03-M2 invoice .typ"
        assert forbidden not in inv_draft, f"Parent brand {forbidden!r} leaked into Stage 03-M2 gmail draft"


def test_template_preview_routes_through_typst_runner_guards_logs_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_env(monkeypatch, tmp_path)
    template_schemas.reset_preview_rate_limits()

    # 1. Non-0.15.1 binary raises TypstVersionError, writes build log, and maps to HTTP 500
    _install_mock_typst(monkeypatch, version_out="typst 0.14.0\n")
    ver_log = tmp_path / "preview_ver_build_log.json"
    with pytest.raises(typst_runner.TypstVersionError):
        template_schemas.compile_template_preview(
            "letterhead",
            payload_overrides={"doc_title": "Version Guard"},
            build_log_path=str(ver_log),
        )
    assert ver_log.is_file()
    ver_log_data = json.loads(ver_log.read_text(encoding="utf-8"))
    assert ver_log_data["typst_version"] == "typst 0.14.0"

    h_ver = _FakeHandler("/api/templates/letterhead/preview", headers={"X-Tenant-Id": "internal"})
    assert template_schemas.handle_post_put_template_schemas(
        h_ver,
        "/api/templates/letterhead/preview",
        {"payload": {"doc_title": "Version Guard"}},
        method="POST",
    )
    assert h_ver.status_code == 500
    assert h_ver.payload["status"] == "ERROR"
    assert h_ver.payload["typst_version"] == "typst 0.14.0"

    # 2. TYPST_STRICT_WARNINGS=1 raises TypstCompileError and maps to HTTP 500 with warning_count
    monkeypatch.setenv("TYPST_STRICT_WARNINGS", "1")
    _install_mock_typst(monkeypatch, compile_stderr="warning: unknown font family: MissingFont\n")
    with pytest.raises(typst_runner.TypstCompileError):
        template_schemas.compile_template_preview(
            "letterhead",
            payload_overrides={"doc_title": "Strict Warn"},
        )

    h_warn = _FakeHandler("/api/templates/letterhead/preview", headers={"X-Tenant-Id": "internal"})
    assert template_schemas.handle_post_put_template_schemas(
        h_warn,
        "/api/templates/letterhead/preview",
        {"payload": {"doc_title": "Strict Warn"}},
        method="POST",
    )
    assert h_warn.status_code == 500
    assert h_warn.payload["status"] == "ERROR"
    assert h_warn.payload["warning_count"] == 1
    monkeypatch.delenv("TYPST_STRICT_WARNINGS", raising=False)

    # 3. TimeoutExpired writes timeout build log, raises TimeoutError, and maps to HTTP 504
    def _timeout_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kw.get("timeout", 1.0))

    monkeypatch.setattr(subprocess, "run", _timeout_run)
    timeout_log = tmp_path / "preview_timeout_build_log.json"
    with pytest.raises(TimeoutError):
        template_schemas.compile_template_preview(
            "letterhead",
            payload_overrides={"doc_title": "Timeout Guard"},
            timeout_seconds=1.5,
            build_log_path=str(timeout_log),
        )
    assert timeout_log.is_file()
    timeout_log_data = json.loads(timeout_log.read_text(encoding="utf-8"))
    assert timeout_log_data["exit_code"] == 124
    assert "timed out" in timeout_log_data["error"].lower()

    h_to = _FakeHandler("/api/templates/letterhead/preview", headers={"X-Tenant-Id": "internal"})
    assert template_schemas.handle_post_put_template_schemas(
        h_to,
        "/api/templates/letterhead/preview",
        {"payload": {"doc_title": "Timeout Guard"}},
        method="POST",
    )
    assert h_to.status_code == 504
    assert h_to.payload["error"] == "preview_timeout"

    # 4. Unsaved tenant_slug + draft_brand compiles without LookupError or duplicate --input flags
    recorded = _install_mock_typst(
        monkeypatch,
        compile_stderr="warning: unknown font family: OptionalFont\n",
    )
    ok_log = tmp_path / "preview_ok_build_log.json"
    res = template_schemas.compile_template_preview(
        "letterhead",
        payload_overrides={"doc_title": "Draft Brand Preview"},
        entity="it_whitelabel",
        white_label=True,
        tenant_slug="unsaved-draft-partner",
        draft_brand={
            "display_name": "Unsaved Draft Partner",
            "primary": "#123456",
            "accent": "#654321",
        },
        strict_warnings=False,
        build_log_path=str(ok_log),
    )
    assert res["status"] == "PASS"
    assert res["typst_version"] == "typst 0.15.1"
    assert res["meta"]["typst_version"] == "typst 0.15.1"
    assert res["meta_file"] == "letterhead_preview.meta.json"
    assert not res["meta_file"].endswith(".pdf.meta.json")
    assert len(res["missing_font_warnings"]) == 1
    assert ok_log.is_file()
    ok_log_data = json.loads(ok_log.read_text(encoding="utf-8"))
    assert ok_log_data["typst_version"] == "typst 0.15.1"
    assert ok_log_data["exit_code"] == 0

    cmd = recorded[-1]
    input_keys = [
        cmd[i + 1].split("=", 1)[0]
        for i in range(len(cmd) - 1)
        if cmd[i] == "--input" and "=" in cmd[i + 1]
    ]
    assert len(input_keys) == len(set(input_keys)), f"Duplicate --input keys found: {input_keys}"
    inputs = _cmd_inputs(cmd)
    assert inputs["brand_name"] == "Unsaved Draft Partner"
    assert inputs["brand_primary"] == "#123456"
    assert inputs["payload_file"] == "/payload.json"
    assert inputs["white_label"] == "true"
