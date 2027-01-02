"""Live Typst 0.15.1 regression tests for null-safe guards and in-project asset staging."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.typst_container

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import branding  # noqa: E402
import doc_helpers  # noqa: E402

_REQUIRES_TYPST = pytest.mark.skipif(
    shutil.which("typst") is None,
    reason="typst binary not installed on PATH",
)

IN_PROJECT_STAMP_PNG = (
    REPO_ROOT
    / "stitch_spatialops_flightdeck_dashboard"
    / "assets"
    / "brand"
    / "spatialops-compass-icon.png"
)
IN_PROJECT_QUOTE_PAYLOAD = REPO_ROOT / "templates" / "examples" / "quote_sow.sample.json"


def _compile_template_raw(
    template_filename: str,
    out_pdf: Path,
    payload: dict[str, Any],
) -> subprocess.CompletedProcess[str]:
    tpl_path = REPO_ROOT / "templates" / template_filename
    cmd = [
        "typst",
        "compile",
        "--root",
        str(REPO_ROOT),
        "--creation-timestamp",
        "0",
        "--input",
        f"payload={json.dumps(payload, ensure_ascii=False, sort_keys=True)}",
        str(tpl_path),
        str(out_pdf),
    ]
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


# ---------------------------------------------------------------------------
# 1. Explicit JSON null fields across all 11 standalone templates
# ---------------------------------------------------------------------------

NULL_PAYLOAD_CASES: list[tuple[str, dict[str, Any]]] = [
    (
        "letterhead.typ",
        {
            "doc_label": None,
            "title": None,
            "subtitle": None,
            "date": None,
            "matter_id": None,
            "sender": None,
            "recipient": {"name": None, "address": None},
            "subject": None,
            "paragraphs": None,
            "sections": None,
            "enclosures": None,
        },
    ),
    (
        "discovery_brief.typ",
        {
            "matter_id": None,
            "title": None,
            "subtitle": None,
            "rev": None,
            "classification": None,
            "timestamp": None,
            "scope_brief": None,
            "discovery_notes": None,
            "architecture_overview": None,
            "kpis": None,
            "discovery_qa": [{"id": None, "question": None, "answer": None}],
            "environment_constraints": [{"category": None, "constraint": None, "requirement": None}],
            "deliverables": [{"id": None, "name": None, "format": None, "gate": None}],
            "risks_dependencies": [{"id": None, "severity": None, "item": None, "mitigation": None}],
            "in_scope": [None, "Valid scope item"],
            "out_of_scope": None,
        },
    ),
    (
        "handoff_signoff.typ",
        {
            "matter_id": None,
            "handoff_id": None,
            "title": None,
            "subtitle": None,
            "rev": None,
            "handoff_summary": None,
            "kpis": None,
            "artifacts": [{"name": None, "scope": None, "size": None, "sha256": None}],
            "acceptance_tests": [{"id": None, "gate": None, "criteria": None, "result": None, "status": None}],
            "warranty_window": None,
            "support_window": None,
            "warranty_terms": [{"clause": None, "detail": None}],
        },
    ),
    (
        "quote_sow.typ",
        {
            "matter_id": None,
            "quote_number": None,
            "title": None,
            "status": None,
            "stamp_image": None,
            "scope_summary": None,
            "subtotal": None,
            "credit_total": None,
            "tax_label": None,
            "tax_amount": None,
            "net_total": None,
            "scope_tiers": [{"tier": None, "label": None, "scope": None, "amount": None, "selected": None}],
            "line_items": [{"item": None, "category": None, "qty": None, "unit_rate": None, "line_total": None}],
            "credits": [{"label": None, "amount": None}],
            "deliverables": [None, "Verified package"],
            "terms": [{"clause": None, "detail": None}],
        },
    ),
    (
        "qa_audit_certificate.typ",
        {
            "doc_code": None,
            "certificate_id": None,
            "matter_id": None,
            "rev": None,
            "status": None,
            "verified_stamp_path": None,
            "stages": [{"stage": None, "gate": None, "status": None, "evidence": None, "verifier": None}],
            "parent_brand_scrub": {
                "white_label_mode": None,
                "scrub_executed": None,
                "leaks_detected": None,
                "checked_surfaces": None,
                "summary": None,
            },
            "isolation_check": {
                "boundary_tag": None,
                "isolated_flag": None,
                "qdrant_firewall": None,
                "drive_route_prefix": None,
                "cross_tenant_leakage": None,
                "status": None,
            },
            "determinism_runs": [
                {
                    "artifact": None,
                    "creation_ts": None,
                    "run1_sha256": None,
                    "run2_sha256": None,
                    "match": None,
                }
            ],
            "auditor": {"name": None, "role": None, "audited_at": None, "notes": None},
        },
    ),
    (
        "field_runsheet.typ",
        {
            "doc_code": None,
            "matter_id": None,
            "dispatch_title": None,
            "site_name": None,
            "site_code": None,
            "contacts": [{"role": None, "name": None, "phone": None, "channel": None, "tier": None}],
            "vlans": [{"vlan_id": None, "name": None, "subnet": None, "gateway": None, "allocation": None, "purpose": None}],
            "poe_ports": [{"port": None, "drop": None, "device": None, "vlans": None, "poe_w": None, "speed": None}],
            "cutover_steps": [{"done": None, "step": None, "target_time": None, "action": None, "owner": None, "verify": None}],
            "rollback_trigger": None,
            "rollback_steps": [{"done": None, "step": None, "action": None}],
        },
    ),
    (
        "whitelabel_brand_kit.typ",
        {
            "doc_code": None,
            "matter_id": None,
            "tenant_name": None,
            "tenant_tagline": None,
            "tenant_issuer": None,
            "white_label": None,
            "zero_parent_mark_verified": None,
            "parent_marks_found": None,
            "isolation_scope": None,
            "wcag_standard": None,
            "palette": [{"token": None, "name": None, "hex": None, "role": None, "contrast_ratio": None, "wcag_level": None}],
            "typography": [{"role": None, "token": None, "family": None, "weight": None, "size_pt": None, "sample": None}],
            "logo_lockups": [{"label": None, "surface": None, "asset_path": None, "format": None, "usage": None}],
            "notes": None,
        },
    ),
    (
        "print_pack_brochure.typ",
        {
            "output_mode": None,
            "page_size": None,
            "white_label": None,
            "doc_code": None,
            "rev": None,
            "brand": {"display_name": None, "entity": None, "tagline": None, "logo_path": None},
            "cover": {"eyebrow": None, "title": None, "subtitle": None, "badge": None},
            "flap": {"eyebrow": None, "heading": None, "quote": None, "highlights": [None, "Highlight"]},
            "back": {"eyebrow": None, "heading": None, "email": None, "phone": None, "website": None, "qr_url": None},
            "inside_panels": [{"num": None, "eyebrow": None, "title": None, "body": None, "bullets": [None]}],
        },
    ),
    (
        "print_pack_cards.typ",
        {
            "output_mode": None,
            "page_size": None,
            "card_mode": None,
            "show_crop_marks": None,
            "doc_code": None,
            "person_name": None,
            "person_title": None,
            "department": None,
            "email": None,
            "phone": None,
            "website": None,
            "location": None,
            "qr_url": None,
            "back_headline": None,
            "back_subtext": None,
            "back_bullets": [None],
            "rack_kpis": [{"k": None, "v": None}],
        },
    ),
    (
        "print_pack_datasheet.typ",
        {
            "output_mode": None,
            "page_size": None,
            "doc_code": None,
            "rev": None,
            "classification": None,
            "title": None,
            "subtitle": None,
            "sku": None,
            "executive_summary": None,
            "kpis": [{"label": None, "value": None, "note": None}],
            "value_props": [{"tag": None, "title": None, "body": None}],
            "specs_headers": None,
            "specs_rows": None,
            "pricing": {"headline": None, "sku_badge": None, "price": None, "unit": None, "details": None, "bullets": [None]},
            "compliance_note": None,
            "cta": {"heading": None, "subtext": None, "url": None, "email": None, "phone": None, "location": None},
        },
    ),
    (
        "print_pack_workbook.typ",
        {
            "output_mode": None,
            "page_size": None,
            "doc_code": None,
            "rev": None,
            "classification": None,
            "edition": None,
            "title": None,
            "subtitle": None,
            "prepared_for": None,
            "cover_summary": None,
            "how_to_use": None,
            "modules": [
                {
                    "number": None,
                    "title": None,
                    "duration": None,
                    "objective": None,
                    "steps": [None, {"text": None, "note": None}],
                    "callout_title": None,
                    "callout_body": None,
                    "notes_title": None,
                    "notes_lines": None,
                }
            ],
            "signoff": {"heading": None, "statement": None, "fields": [None, "Signature"]},
        },
    ),
]


@_REQUIRES_TYPST
@pytest.mark.parametrize("template_filename,payload", NULL_PAYLOAD_CASES, ids=[c[0] for c in NULL_PAYLOAD_CASES])
def test_all_11_templates_compile_with_explicit_json_nulls(
    tmp_path: Path,
    template_filename: str,
    payload: dict[str, Any],
) -> None:
    out_pdf = tmp_path / f"{template_filename}.pdf"
    proc = _compile_template_raw(template_filename, out_pdf, payload)
    assert proc.returncode == 0, f"{template_filename} crashed on JSON nulls:\n{proc.stderr}"
    assert out_pdf.is_file() and out_pdf.stat().st_size > 500


# ---------------------------------------------------------------------------
# 2. Empty QR URLs across all 3 QR templates
# ---------------------------------------------------------------------------

EMPTY_QR_CASES: list[tuple[str, str, dict[str, Any]]] = [
    ("brochure-digital-empty-qr", "print_pack_brochure.typ", {"output_mode": "digital", "back": {"qr_url": "", "website": ""}}),
    ("brochure-print-empty-qr", "print_pack_brochure.typ", {"output_mode": "print", "back": {"qr_url": "", "website": ""}}),
    ("cards-business-empty-qr", "print_pack_cards.typ", {"card_mode": "business_card", "qr_url": "", "website": ""}),
    ("cards-rack-empty-qr", "print_pack_cards.typ", {"card_mode": "rack_card", "qr_url": "", "website": ""}),
    ("datasheet-digital-empty-qr", "print_pack_datasheet.typ", {"output_mode": "digital", "cta": {"url": ""}}),
    ("datasheet-print-empty-qr", "print_pack_datasheet.typ", {"output_mode": "print", "cta": {"url": ""}}),
]


@_REQUIRES_TYPST
@pytest.mark.parametrize("case_id,template_filename,payload", EMPTY_QR_CASES, ids=[c[0] for c in EMPTY_QR_CASES])
def test_qr_templates_compile_with_empty_qr_urls(
    tmp_path: Path,
    case_id: str,
    template_filename: str,
    payload: dict[str, Any],
) -> None:
    out_pdf = tmp_path / f"{case_id}.pdf"
    proc = _compile_template_raw(template_filename, out_pdf, payload)
    assert proc.returncode == 0, f"{case_id} crashed on empty QR URL:\n{proc.stderr}"
    assert out_pdf.is_file() and out_pdf.stat().st_size > 500


# ---------------------------------------------------------------------------
# 3. Sparse KPI card dictionaries in discovery_brief and handoff_signoff
# ---------------------------------------------------------------------------

SPARSE_KPI_CARDS: list[dict[str, Any]] = [
    {"label": "ONLY LABEL"},
    {"value": "ONLY VALUE"},
    {},
    {"label": None, "value": None, "note": None, "color": None},
]


@_REQUIRES_TYPST
@pytest.mark.parametrize("template_filename", ["discovery_brief.typ", "handoff_signoff.typ"])
def test_kpi_grid_templates_compile_with_sparse_kpi_dicts(
    tmp_path: Path,
    template_filename: str,
) -> None:
    out_pdf = tmp_path / f"{template_filename}.sparse_kpi.pdf"
    proc = _compile_template_raw(template_filename, out_pdf, {"kpis": SPARSE_KPI_CARDS})
    assert proc.returncode == 0, f"{template_filename} crashed on sparse KPI dicts:\n{proc.stderr}"
    assert out_pdf.is_file() and out_pdf.stat().st_size > 500


# ---------------------------------------------------------------------------
# 4. In-project asset staging for qa_audit_certificate, whitelabel_brand_kit,
#    and quote_sow (both direct and staged temporary-root builds)
# ---------------------------------------------------------------------------


def test_direct_build_does_not_force_staging_for_in_project_assets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    recorded_roots: list[str] = []
    staged_stamp_present: list[bool] = []

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1 (test)\n", stderr="")
        root_idx = cmd.index("--root")
        root_dir = cmd[root_idx + 1]
        recorded_roots.append(root_dir)
        staged_stamp_present.append(
            (Path(root_dir) / IN_PROJECT_STAMP_PNG.relative_to(REPO_ROOT)).is_file()
        )
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\ndirect\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    pdf_out = tmp_path / "cert_direct.pdf"
    res = branding.compile_dynamic_template(
        "qa_audit_certificate",
        str(pdf_out),
        "SpatialOps",
        payload={
            "certificate_id": "CERT-DIRECT-01",
            "status": "VERIFIED",
            "verified_stamp_path": str(IN_PROJECT_STAMP_PNG),
        },
        created_at="2026-12-26T00:00:00Z",
        use_payload_file_input=False,
    )
    assert res["status"] == "PASS"
    assert len(recorded_roots) == 1
    assert staged_stamp_present == [True]


def test_whitelabel_scrubs_parent_assets_and_never_stages_them() -> None:
    payload = {
        "logo_lockups": [
            {
                "label": "PARENT MARK",
                "surface": "dark",
                "asset_path": str(IN_PROJECT_STAMP_PNG),
            }
        ]
    }
    updated, staged = branding._prepare_payload_assets(
        "whitelabel_brand_kit",
        payload,
        str(REPO_ROOT),
        white_label=True,
        extra_assets={},
    )
    assert updated["logo_lockups"][0]["asset_path"] == ""
    assert staged == {}


@_REQUIRES_TYPST
def test_staged_compile_qa_audit_certificate_with_in_project_stamp(tmp_path: Path) -> None:
    pdf_out = tmp_path / "qa_cert_staged.pdf"
    res = branding.compile_dynamic_template(
        "qa_audit_certificate",
        str(pdf_out),
        "SpatialOps",
        payload={
            "certificate_id": "CERT-STAGED-01",
            "status": "VERIFIED",
            "verified_stamp_path": str(IN_PROJECT_STAMP_PNG),
        },
        created_at="2026-12-26T00:00:00Z",
        use_payload_file_input=True,
    )
    assert res["status"] == "PASS"
    assert pdf_out.is_file() and pdf_out.stat().st_size > 1000


@_REQUIRES_TYPST
def test_staged_compile_whitelabel_brand_kit_with_in_project_lockup(tmp_path: Path) -> None:
    pdf_out = tmp_path / "brand_kit_staged.pdf"
    res = branding.compile_dynamic_template(
        "whitelabel_brand_kit",
        str(pdf_out),
        "SpatialOps",
        payload={
            "tenant_name": "SpatialOps",
            "white_label": False,
            "logo_lockups": [
                {
                    "label": "DARK LOCKUP",
                    "surface": "dark",
                    "asset_path": str(IN_PROJECT_STAMP_PNG),
                    "format": "PNG",
                    "usage": "Masthead",
                }
            ],
        },
        created_at="2026-12-26T00:00:00Z",
        use_payload_file_input=True,
    )
    assert res["status"] == "PASS"
    assert pdf_out.is_file() and pdf_out.stat().st_size > 1000


@_REQUIRES_TYPST
def test_staged_compile_quote_sow_with_in_project_stamp_and_external_payload_file(
    tmp_path: Path,
) -> None:
    ext_payload = tmp_path / "external_quote_payload.json"
    ext_payload.write_text(
        json.dumps(
            {
                "matter_id": "MAT-20261226-901",
                "quote_number": "QTE-STAGED-901",
                "status": "APPROVED",
            }
        ),
        encoding="utf-8",
    )
    pdf_out = tmp_path / "quote_sow_staged_stamp.pdf"
    res = doc_helpers.compile_lifecycle_template(
        "quote_sow",
        str(pdf_out),
        entity="SpatialOps",
        payload_file=str(ext_payload),
        input_mode="payload_file",
        stamp_image=str(IN_PROJECT_STAMP_PNG),
        created_at="2026-12-26T00:00:00Z",
    )
    assert res["status"] == "PASS"
    assert pdf_out.is_file() and pdf_out.stat().st_size > 1000


@_REQUIRES_TYPST
def test_staged_compile_quote_sow_with_in_project_payload_file_and_external_stamp(
    tmp_path: Path,
) -> None:
    ext_stamp = tmp_path / "external_stamp.png"
    shutil.copy2(IN_PROJECT_STAMP_PNG, ext_stamp)
    pdf_out = tmp_path / "quote_sow_staged_payload_file.pdf"
    res = doc_helpers.compile_lifecycle_template(
        "quote_sow",
        str(pdf_out),
        entity="SpatialOps",
        payload_file=str(IN_PROJECT_QUOTE_PAYLOAD),
        input_mode="payload_file",
        stamp_image=str(ext_stamp),
        created_at="2026-12-26T00:00:00Z",
    )
    assert res["status"] == "PASS"
    assert pdf_out.is_file() and pdf_out.stat().st_size > 1000
