"""Unit and integration tests for the unified 11-template Typst catalog and parity verification."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.typst_container

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(REPO_ROOT), str(REPO_ROOT / "backend"), str(REPO_ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import branding  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import print_pack  # noqa: E402
import routes_get  # noqa: E402
import routes_stage02c_04  # noqa: E402
import template_catalog  # noqa: E402
import verify_typst_parity  # noqa: E402

EXPECTED_TEMPLATES = sorted(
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

_REQUIRES_TYPST = pytest.mark.skipif(
    shutil.which("typst") is None,
    reason="typst binary not installed on PATH",
)


class _FakeHandler:
    def __init__(self, path: str = "", tenant_id: str = "internal") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id}
        self.status_code: int = 0
        self.payload: dict[str, Any] = {}

    def _send_json(self, code: int, payload: dict[str, Any], send_body: bool = True) -> None:
        self.status_code = code
        self.payload = payload


def test_list_typst_templates_returns_exactly_11_and_omits_both_partials() -> None:
    templates = doc_helpers.list_typst_templates()
    names = sorted(t["name"] for t in templates)
    assert len(templates) == 11
    assert names == EXPECTED_TEMPLATES
    assert "brand_theme" not in names
    assert "print_pack_helpers" not in names

    # Every entry must have non-empty compile_endpoint and example_payload pointing to a real file
    for entry in templates:
        assert entry.get("compile_endpoint"), f"Missing compile_endpoint for {entry['name']}"
        assert entry.get("example_payload"), f"Missing example_payload for {entry['name']}"
        assert (REPO_ROOT / entry["path"]).is_file(), f"Missing template file: {entry['path']}"
        assert (REPO_ROOT / entry["example_payload"]).is_file(), (
            f"Missing example payload: {entry['example_payload']}"
        )

    # Exact parity with branding.DYNAMIC_TEMPLATES and canonical catalog
    assert sorted(branding.DYNAMIC_TEMPLATES.keys()) == names
    assert sorted(template_catalog.CANONICAL_TEMPLATE_CATALOG.keys()) == names

    # GET /api/templates returns the exact same 11 templates
    handler = _FakeHandler(path="/api/templates")
    routes_get.handle_get(handler)
    assert handler.status_code == 200
    api_names = sorted(t["name"] for t in handler.payload["templates"])
    assert api_names == EXPECTED_TEMPLATES


def test_canonical_catalog_derives_print_pack_and_lifecycle_registries() -> None:
    assert list(print_pack.PRINT_PACK_TEMPLATES.keys()) == [
        "datasheet",
        "workbook",
        "cards",
        "brochure",
    ]
    for short_key, spec in print_pack.PRINT_PACK_TEMPLATES.items():
        canonical_name = f"print_pack_{short_key}"
        cat_entry = template_catalog.CANONICAL_TEMPLATE_CATALOG[canonical_name]
        assert spec["template_file"] == cat_entry["path"]
        assert spec["example_payloads"] == cat_entry["example_payloads"]
        assert print_pack.resolve_template_entry(short_key)["key"] == short_key
        assert print_pack.resolve_template_entry(canonical_name)["key"] == short_key
        assert print_pack.resolve_template_entry(f"{canonical_name}.typ")["key"] == short_key

    assert sorted(doc_helpers.LIFECYCLE_TEMPLATES.keys()) == [
        "discovery_brief",
        "handoff_signoff",
        "quote_sow",
    ]
    for name, lc_spec in doc_helpers.LIFECYCLE_TEMPLATES.items():
        cat_entry = template_catalog.CANONICAL_TEMPLATE_CATALOG[name]
        assert lc_spec["template_rel"] == cat_entry["path"]
        assert lc_spec["sample_rel"] == cat_entry["example_payload"]
        assert lc_spec["filename_prefix"] == cat_entry["output_stem"]


def test_catalog_covers_all_16_example_json_fixtures() -> None:
    discovered = verify_typst_parity._discover_example_fixtures()
    assert len(discovered) == 16
    disk_files = sorted((REPO_ROOT / "templates" / "examples").glob("*.json"))
    assert len(disk_files) == 16
    assert {p.name for _, p in discovered} == {p.name for p in disk_files}


def test_brochure_has_no_unused_classification_key() -> None:
    brochure_typ = (REPO_ROOT / "templates" / "print_pack_brochure.typ").read_text(encoding="utf-8")
    assert "classification:" not in brochure_typ

    for fname in ("print_pack_brochure_digital.json", "print_pack_brochure_print.json"):
        data = json.loads((REPO_ROOT / "templates" / "examples" / fname).read_text(encoding="utf-8"))
        assert "classification" not in data, f"Unused classification key still present in {fname}"


def test_post_api_templates_compile_accepts_all_11_templates_and_stages_print_pack_helpers(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    mid = "MAT-20261226-401"
    db.create_matter("internal", mid, entity="SpatialOps", nickname="All 11 Templates")

    staged_checks: dict[str, bool] = {}

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if "--version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        root_dir = Path(cmd[cmd.index("--root") + 1])
        tpl_path = Path(cmd[-2])
        if tpl_path.name.startswith("print_pack_"):
            staged_checks[tpl_path.name] = (
                root_dir / "templates" / "print_pack_helpers.typ"
            ).is_file() and (root_dir / "templates" / "brand_theme.typ").is_file()
        out_pdf = Path(cmd[-1])
        out_pdf.write_bytes(b"%PDF-1.4\n" + hashlib.sha256(tpl_path.name.encode()).digest())
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    for tpl_name in EXPECTED_TEMPLATES:
        example_rel = template_catalog.CANONICAL_TEMPLATE_CATALOG[tpl_name]["example_payload"]
        handler = _FakeHandler()
        handled = routes_stage02c_04.handle_post_stage02c_04(
            handler,
            "/api/templates/compile",
            {
                "template": tpl_name,
                "matter_id": mid,
                "payload_file": example_rel,
            },
        )
        assert handled is True
        assert handler.status_code == 200, f"{tpl_name} failed: {handler.payload}"
        assert handler.payload["status"] == "PASS"
        assert handler.payload["template_name"] == tpl_name

    # Confirm all 4 print pack templates staged print_pack_helpers.typ + brand_theme.typ
    assert len(staged_checks) == 4
    assert all(staged_checks.values()), f"Missing staged partials: {staged_checks}"

    # Unknown template rejected with HTTP 400 listing all 11 allowed names
    bad = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        bad,
        "/api/templates/compile",
        {"template": "does_not_exist", "matter_id": mid},
    )
    assert bad.status_code == 400
    assert bad.payload["error"] == "unknown_template"
    assert bad.payload["allowed"] == EXPECTED_TEMPLATES


@_REQUIRES_TYPST
def test_live_verify_typst_parity_covers_all_11_templates_and_16_examples() -> None:
    manifest = verify_typst_parity.run_fixture_matrix(repeat=2)
    assert manifest["synthetic_fixture_count"] == 10
    assert manifest["standalone_template_count"] == 55
    assert manifest["example_fixture_count"] == 80
    assert manifest["fixture_count"] == 145
    assert manifest["deterministic_count"] == 145
    assert manifest["whitelabel_leak_count"] == 0
    assert manifest["nondeterministic"] == []
    for tpl_name in EXPECTED_TEMPLATES:
        for entity_label, _white_label in verify_typst_parity.ENTITY_MATRIX:
            key = f"template::{tpl_name}::{entity_label}::default"
            assert key in manifest["fixtures"]
            assert manifest["fixtures"][key]["deterministic"] is True
            assert manifest["fixtures"][key]["pdf_bytes"] > 1000
    for tpl_name, example_path in verify_typst_parity._discover_example_fixtures():
        for entity_label, _white_label in verify_typst_parity.ENTITY_MATRIX:
            key = f"example::{tpl_name}::{example_path.name}::{entity_label}"
            assert key in manifest["fixtures"]
            assert manifest["fixtures"][key]["deterministic"] is True
            assert manifest["fixtures"][key]["pdf_bytes"] > 1000


@pytest.mark.parametrize("brand_mark", ("SpatialOps", "SLCreations", "Defiant Fungi"))
def test_whitelabel_leak_scanner_detects_poisoned_pdf_and_sidecar(
    tmp_path: Path,
    brand_mark: str,
) -> None:
    clean_stream = zlib.compress(b"BT /f0 10 Tf (Neutral Tenant Report) Tj ET")
    clean_pdf = tmp_path / "clean.pdf"
    clean_pdf.write_bytes(b"%PDF-1.4\n1 0 obj\n<< /Filter /FlateDecode >>\nstream\n" + clean_stream + b"\nendstream\nendobj\n%%EOF\n")
    clean_meta = tmp_path / "clean.pdf.meta.json"
    clean_meta.write_text(json.dumps({"brand": "it_whitelabel", "pdf": "clean.pdf"}), encoding="utf-8")
    assert verify_typst_parity.scan_whitelabel_leaks(clean_pdf, clean_meta) == []

    # 1. Poisoned raw PDF bytes
    raw_poison_pdf = tmp_path / "raw_poison.pdf"
    raw_poison_pdf.write_bytes(f"%PDF-1.4\n/Title ({brand_mark} Confidential)\n%%EOF\n".encode("utf-8"))
    raw_leaks = verify_typst_parity.scan_whitelabel_leaks(raw_poison_pdf, clean_meta)
    assert raw_leaks, f"Expected raw PDF leak detection for {brand_mark}"

    # 2. Poisoned FlateDecode stream
    flate_payload = zlib.compress(f"BT /f0 10 Tf (Issued by {brand_mark}) Tj ET".encode("utf-8"))
    flate_poison_pdf = tmp_path / "flate_poison.pdf"
    flate_poison_pdf.write_bytes(
        b"%PDF-1.4\n1 0 obj\n<< /Filter /FlateDecode >>\nstream\n" + flate_payload + b"\nendstream\nendobj\n%%EOF\n"
    )
    flate_leaks = verify_typst_parity.scan_whitelabel_leaks(flate_poison_pdf, clean_meta)
    assert flate_leaks, f"Expected FlateDecode stream leak detection for {brand_mark}"

    # 3. Poisoned .meta.json sidecar
    poison_meta = tmp_path / "poison.pdf.meta.json"
    poison_meta.write_text(
        json.dumps({"brand": "it_whitelabel", "issuer": f"Powered by {brand_mark}"}),
        encoding="utf-8",
    )
    meta_leaks = verify_typst_parity.scan_whitelabel_leaks(clean_pdf, poison_meta)
    assert meta_leaks, f"Expected .meta.json sidecar leak detection for {brand_mark}"


@pytest.mark.parametrize("brand_mark", ("SpatialOps", "SLCreations", "Defiant Fungi"))
@pytest.mark.parametrize("poison_target", ("pdf_stream", "meta_sidecar"))
def test_verify_typst_parity_main_exits_nonzero_on_whitelabel_leak(
    monkeypatch: pytest.MonkeyPatch,
    brand_mark: str,
    poison_target: str,
) -> None:
    """Injecting a parent brand mark into a white-label PDF or .meta.json fails verify_typst_parity.main closed."""
    monkeypatch.setattr(verify_typst_parity.typst_runner, "verify_typst_version", lambda: "typst 0.15.1")
    monkeypatch.setattr(
        verify_typst_parity,
        "_discover_standalone_templates",
        lambda: [{"name": "letterhead"}],
    )
    monkeypatch.setattr(verify_typst_parity, "_discover_example_fixtures", lambda: [])
    monkeypatch.setattr(verify_typst_parity, "ENTITY_MATRIX", (("FieldIT-WhiteLabel", True),))

    def fake_compile_typst(
        typ_path: str,
        pdf_path: str,
        entity: str,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        out_pdf = Path(pdf_path)
        payload = b"%PDF-1.4\n1 0 obj\n<< /Filter /FlateDecode >>\nstream\n" + zlib.compress(b"Neutral OK") + b"\nendstream\nendobj\n%%EOF\n"
        out_pdf.write_bytes(payload)
        return verify_typst_parity.typst_runner.TypstCompileResult(
            exit_code=0,
            typst_version="typst 0.15.1",
            entity="it_whitelabel",
            pdf_path=str(out_pdf),
            pdf_bytes=len(payload),
            pdf_sha256=hashlib.sha256(payload).hexdigest(),
            warnings=[],
            stderr="",
        )

    def fake_compile_dynamic_template(
        template_name: str,
        pdf_path: str,
        entity_label: str,
        *,
        meta_path: str | None = None,
        white_label: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        out_pdf = Path(pdf_path)
        stream_text = (
            f"BT /f0 10 Tf ({brand_mark}) Tj ET".encode("utf-8")
            if poison_target == "pdf_stream"
            else b"BT /f0 10 Tf (Neutral Tenant) Tj ET"
        )
        payload = (
            b"%PDF-1.4\n1 0 obj\n<< /Filter /FlateDecode >>\nstream\n"
            + zlib.compress(stream_text)
            + b"\nendstream\nendobj\n%%EOF\n"
        )
        out_pdf.write_bytes(payload)
        if meta_path:
            meta_obj = {
                "brand": "it_whitelabel",
                "white_label": white_label,
                "note": f"leaked {brand_mark}" if poison_target == "meta_sidecar" else "clean",
            }
            Path(meta_path).write_text(json.dumps(meta_obj), encoding="utf-8")
        return {
            "brand": "it_whitelabel",
            "white_label": white_label,
            "pdf_sha256": hashlib.sha256(payload).hexdigest(),
            "pdf_bytes": len(payload),
            "warnings": [],
            "stderr": "",
        }

    monkeypatch.setattr(verify_typst_parity.typst_runner, "compile_typst", fake_compile_typst)
    monkeypatch.setattr(verify_typst_parity.branding, "compile_dynamic_template", fake_compile_dynamic_template)

    rc = verify_typst_parity.main(["--repeat", "1"])
    assert rc != 0, f"Expected non-zero exit for {brand_mark} leak in {poison_target}"
