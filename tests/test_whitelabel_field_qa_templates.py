"""Tests for white-label, field-ops, and QA-compliance Typst 0.15.1 templates & backend compiler."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.typst_container

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import branding  # noqa: E402
import db  # noqa: E402
import routes_get  # noqa: E402
import routes_stage02c_04  # noqa: E402

TEMPLATE_NAMES = (
    "whitelabel_brand_kit",
    "field_runsheet",
    "qa_audit_certificate",
)
ALL_AVENUES = (
    "SpatialOps",
    "SLCreations",
    "Defiant Fungi",
    "FieldIT",
    "FieldIT-WhiteLabel",
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class _FakeHandler:
    def __init__(self, path: str = "", tenant_id: str = "internal") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": tenant_id}
        self.status_code: int = 0
        self.payload: dict[str, Any] = {}

    def _send_json(self, code: int, payload: dict[str, Any], send_body: bool = True) -> None:
        self.status_code = code
        self.payload = payload


def _font_paths_from_env() -> list[str]:
    raw = os.environ.get("TYPST_FONT_PATHS", "").strip()
    if not raw:
        return []
    return [p for p in raw.split(os.pathsep) if p and os.path.isdir(p)]


def test_scope_boundaries_and_template_structure() -> None:
    templates_dir = REPO_ROOT / "templates"
    theme_src = (templates_dir / "brand_theme.typ").read_text(encoding="utf-8")
    assert 'sys.inputs.at("payload"' in theme_src
    assert 'sys.inputs.at("payload_file"' in theme_src
    for name in TEMPLATE_NAMES:
        typ_file = templates_dir / f"{name}.typ"
        example_file = templates_dir / "examples" / f"{name}.json"
        assert typ_file.is_file(), f"Missing template: {typ_file}"
        assert example_file.is_file(), f"Missing example payload: {example_file}"

        src = typ_file.read_text(encoding="utf-8")
        assert '#import "brand_theme.typ": *' in src
        for helper in ("brand_page_setup", "doc_masthead", "section_bar", "kpi_grid", "brand_table"):
            assert helper in src, f"{name}.typ must reuse brand_theme.typ helper {helper}"
        assert "load_payload(default-data)" in src
        assert "default-data" in src

        # Ensure example JSON parses cleanly as a dict
        example_obj = json.loads(example_file.read_text(encoding="utf-8"))
        assert isinstance(example_obj, dict)


def test_escaping_and_white_label_sanitization_helpers() -> None:
    tricky = "Drop #42 @rack_1 $100 <vlan> *bold* [iso] `cmd` ~tilde //note\n= Heading"
    escaped = branding.escape_typst_snippet(tricky)
    assert r"\#" in escaped
    assert r"\@" in escaped
    assert r"\$" in escaped
    assert r"\<vlan\>" in escaped
    assert r"\/" in escaped
    assert r"\=" in escaped

    lit = branding.format_typst_string_literal('Quoted "rack" \\ path')
    assert lit.startswith('"') and lit.endswith('"')
    assert r'\"rack\"' in lit

    md_out = branding.render_markdown_section(
        "# Ignored\n## Scope\n- **SpatialOps, LLC** test `code`",
        white_label=True,
    )
    assert "spatialops" not in md_out.lower()
    assert "#raw(" in md_out

    csv_out = branding.render_csv_bom_section(
        "Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\n"
        "SpatialOps Patch Panel,Hardware,1,120.00,120.00\n"
        "Net Total,TOTAL,-,-,120.00\n",
        white_label=True,
    )
    assert "#brand_table(" in csv_out
    assert "spatialops" not in csv_out.lower()

    poisoned = {
        "tenant_name": "SpatialOps, LLC White-Label Tenant",
        "notes": "Includes SLCreations and Defiant Fungi references TODO PLACEHOLDER",
        "logo_lockups": [
            {"label": "DARK", "asset_path": "templates/assets/brand/spatialops-compass-emblem.png"}
        ],
    }
    clean = branding.sanitize_template_payload(poisoned, white_label=True)
    dumped = json.dumps(clean).lower()
    for bad in ("spatialops", "slcreations", "defiant fungi", "todo", "placeholder"):
        assert bad not in dumped
    assert clean["logo_lockups"][0]["asset_path"] == ""


def test_compile_dynamic_template_fails_closed_on_unknown_entity_or_conflicting_override(
    tmp_path: Path,
) -> None:
    pdf_out = tmp_path / "out.pdf"
    with pytest.raises(ValueError, match="Unknown template"):
        branding.compile_dynamic_template("nonexistent_template", str(pdf_out), "SpatialOps")

    with pytest.raises(ValueError, match="Unrecognized"):
        branding.compile_dynamic_template("field_runsheet", str(pdf_out), "UnknownCorp")

    with pytest.raises(ValueError, match="conflicts with white-label lock"):
        branding.compile_dynamic_template(
            "field_runsheet",
            str(pdf_out),
            "FieldIT",
            brand_override="SpatialOps",
        )

    with pytest.raises(ValueError, match="conflicts with white-label lock"):
        branding.compile_dynamic_template(
            "whitelabel_brand_kit",
            str(pdf_out),
            "SpatialOps",
            brand_override="SLCreations",
            white_label=True,
        )


def test_compile_dynamic_template_mocked_scoped_root_timestamp_and_meta_sidecar(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    recorded: list[list[str]] = []

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        recorded.append(list(cmd))
        root_idx = cmd.index("--root")
        assert cmd[root_idx + 1] != "/"
        ts_idx = cmd.index("--creation-timestamp")
        out_pdf = Path(cmd[-1])
        out_pdf.write_bytes(
            b"%PDF-1.4\n" + hashlib.sha256((" ".join(cmd[ts_idx : ts_idx + 2])).encode()).digest()
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    pdf_out = tmp_path / "cert.pdf"
    res = branding.compile_dynamic_template(
        "qa_audit_certificate",
        str(pdf_out),
        "FieldIT-WhiteLabel",
        payload={"certificate_id": "CERT-TEST-01", "status": "VERIFIED"},
        created_at=None,
    )
    assert res["status"] == "PASS"
    assert res["brand"] == "it_whitelabel"
    assert res["white_label"] is True
    assert res["creation_timestamp"] == 0
    assert _SHA256_RE.fullmatch(res["pdf_sha256"])

    meta_path = Path(res["meta_path"])
    assert meta_path.is_file()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["template"] == "qa_audit_certificate.typ"
    assert meta["pdf"] == "cert.pdf"
    assert meta["compiled_at"] == res["compiled_at"]
    assert meta["pdf_sha256"] == res["pdf_sha256"]
    assert meta["creation_timestamp"] == 0
    assert len(recorded) == 1
    assert "--input" in recorded[0]
    assert "brand_entity=it_whitelabel" in recorded[0]


def test_api_templates_list_and_compile_routes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    db.create_matter("internal", "MAT-20261226-301", entity="FieldIT-WhiteLabel", nickname="Field Cutover")

    # GET /api/templates
    get_handler = _FakeHandler(path="/api/templates")
    routes_get.handle_get(get_handler)
    assert get_handler.status_code == 200
    by_name = {t["name"]: t for t in get_handler.payload["templates"]}
    assert set(TEMPLATE_NAMES).issubset(set(by_name))
    for name in TEMPLATE_NAMES:
        assert by_name[name]["compile_endpoint"] == "/api/templates/compile"
        assert by_name[name]["example_payload"] == f"templates/examples/{name}.json"

    # POST /api/templates/compile rejects unknown template
    bad_tpl = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        bad_tpl, "/api/templates/compile", {"template": "nonexistent_template", "matter_id": "MAT-20261226-301"}
    )
    assert bad_tpl.status_code == 400
    assert bad_tpl.payload["error"] == "unknown_template"
    assert len(bad_tpl.payload["allowed"]) == 11

    # POST /api/templates/compile fails closed on conflicting brand_override for white-label matter
    bad_brand = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        bad_brand,
        "/api/templates/compile",
        {
            "template": "field_runsheet",
            "matter_id": "MAT-20261226-301",
            "brand_override": "SpatialOps",
        },
    )
    assert bad_brand.status_code == 422

    # Mock typst subprocess and verify successful compile + workspace copy + sidecar
    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\nmock-field-runsheet")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    ok_handler = _FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        ok_handler,
        "/api/templates/compile",
        {
            "template": "field_runsheet",
            "matter_id": "MAT-20261226-301",
            "payload": {"site_code": "SLC-09", "dispatch_title": "SpatialOps Cutover"},
        },
    )
    assert ok_handler.status_code == 200
    assert ok_handler.payload["status"] == "PASS"
    assert ok_handler.payload["brand"] == "it_whitelabel"
    assert ok_handler.payload["white_label"] is True
    assert _SHA256_RE.fullmatch(ok_handler.payload["pdf_sha256"])
    pdf_name = ok_handler.payload["pdf"]
    meta_name = ok_handler.payload["meta_file"]
    tdir = tmp_path / "data" / "tenants" / "internal"
    assert (tdir / pdf_name).is_file()
    assert (tdir / meta_name).is_file()
    assert (tdir / "MAT-20261226-301" / pdf_name).is_file()
    assert (tdir / "MAT-20261226-301" / meta_name).is_file()


@pytest.mark.skipif(shutil.which("typst") is None, reason="typst binary not installed on PATH")
@pytest.mark.parametrize("template_name", TEMPLATE_NAMES)
def test_live_typst_standalone_default_inline_and_payload_file(
    template_name: str,
    tmp_path: Path,
) -> None:
    typ_path = REPO_ROOT / "templates" / f"{template_name}.typ"
    example_path = REPO_ROOT / "templates" / "examples" / f"{template_name}.json"
    font_args: list[str] = []
    for fp in _font_paths_from_env():
        font_args.extend(["--font-path", fp])

    # 1. Standalone default-data compile (no --input)
    default_pdf = tmp_path / f"{template_name}_default.pdf"
    p_def = subprocess.run(
        ["typst", "compile", *font_args, "--creation-timestamp", "0", str(typ_path), str(default_pdf)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_def.returncode == 0, p_def.stderr
    assert default_pdf.is_file() and default_pdf.stat().st_size > 1000
    if font_args:
        assert "unknown font family" not in p_def.stderr.lower(), p_def.stderr

    # 2. Inline --input payload='<json>' with tricky Typst punctuation characters
    inline_payload = json.loads(example_path.read_text(encoding="utf-8"))
    inline_payload["doc_code"] = "ESC-#1-$2-@3_<4>_[5]_~6"
    inline_pdf = tmp_path / f"{template_name}_inline.pdf"
    p_inl = subprocess.run(
        [
            "typst",
            "compile",
            "--root",
            str(REPO_ROOT),
            *font_args,
            "--creation-timestamp",
            "0",
            "--input",
            f"payload={json.dumps(inline_payload)}",
            str(typ_path),
            str(inline_pdf),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_inl.returncode == 0, p_inl.stderr
    assert inline_pdf.is_file() and inline_pdf.stat().st_size > 1000

    # 3. --input payload_file='/templates/examples/<name>.json'
    file_pdf = tmp_path / f"{template_name}_file.pdf"
    p_file = subprocess.run(
        [
            "typst",
            "compile",
            "--root",
            str(REPO_ROOT),
            *font_args,
            "--creation-timestamp",
            "0",
            "--input",
            f"payload_file=/templates/examples/{template_name}.json",
            str(typ_path),
            str(file_pdf),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p_file.returncode == 0, p_file.stderr
    assert file_pdf.is_file() and file_pdf.stat().st_size > 1000


@pytest.mark.skipif(shutil.which("typst") is None, reason="typst binary not installed on PATH")
@pytest.mark.parametrize("template_name", TEMPLATE_NAMES)
def test_live_typst_byte_identical_determinism_and_sidecar(
    template_name: str,
    tmp_path: Path,
) -> None:
    example_path = REPO_ROOT / "templates" / "examples" / f"{template_name}.json"
    font_paths = _font_paths_from_env()
    fixed_created_at = "2026-12-26T00:00:00Z"

    pdf1 = tmp_path / f"{template_name}_run1.pdf"
    r1 = branding.compile_dynamic_template(
        template_name,
        str(pdf1),
        "FieldIT-WhiteLabel",
        payload_file=str(example_path),
        created_at=fixed_created_at,
        font_paths=font_paths,
    )
    assert r1["status"] == "PASS"
    assert _SHA256_RE.fullmatch(r1["pdf_sha256"])

    time.sleep(1.1)

    pdf2 = tmp_path / f"{template_name}_run2.pdf"
    r2 = branding.compile_dynamic_template(
        template_name,
        str(pdf2),
        "FieldIT-WhiteLabel",
        payload_file=str(example_path),
        created_at=fixed_created_at,
        font_paths=font_paths,
    )
    assert r2["status"] == "PASS"
    assert r1["pdf_sha256"] == r2["pdf_sha256"], f"Non-deterministic build for {template_name}"
    assert pdf1.read_bytes() == pdf2.read_bytes()

    meta = json.loads(Path(r2["meta_path"]).read_text(encoding="utf-8"))
    assert meta["template"] == f"{template_name}.typ"
    assert meta["pdf"] == pdf2.name
    assert meta["pdf_sha256"] == r2["pdf_sha256"]
    assert meta["compiled_at"] == r2["compiled_at"]


@pytest.mark.skipif(shutil.which("typst") is None, reason="typst binary not installed on PATH")
def test_live_typst_multi_brand_white_label_isolation_and_verified_stamp(
    tmp_path: Path,
) -> None:
    font_paths = _font_paths_from_env()
    # Compile across all 5 avenues
    for idx, avenue in enumerate(ALL_AVENUES):
        out_pdf = tmp_path / f"brand_kit_{idx}.pdf"
        res = branding.compile_dynamic_template(
            "whitelabel_brand_kit",
            str(out_pdf),
            avenue,
            payload_file=str(REPO_ROOT / "templates" / "examples" / "whitelabel_brand_kit.json"),
            created_at="2026-12-26T00:00:00Z",
            font_paths=font_paths,
        )
        assert res["status"] == "PASS"
        assert out_pdf.is_file() and out_pdf.stat().st_size > 1000
        if font_paths:
            assert not res["warnings"], f"Unexpected warnings for {avenue}: {res['warnings']}"

    # White-label zero-parent-mark check with poisoned payload
    poisoned_pdf = tmp_path / "wl_scrubbed.pdf"
    wl_res = branding.compile_dynamic_template(
        "field_runsheet",
        str(poisoned_pdf),
        "FieldIT-WhiteLabel",
        payload={
            "dispatch_title": "SpatialOps, LLC & SLCreations Switch Refresh",
            "site_name": "Defiant Fungi Lab Closet",
            "rollback_trigger": "Notify SpatialOps if link fails",
        },
        created_at="2026-12-26T00:00:00Z",
        font_paths=font_paths,
    )
    assert wl_res["white_label"] is True
    raw_pdf = poisoned_pdf.read_bytes().lower()
    for mark in (b"spatialops", b"slcreations", b"defiant fungi"):
        assert mark not in raw_pdf

    # Optional stamp-verified-cyan.png staging on qa_audit_certificate when status == VERIFIED
    src_png = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "brand" / "spatialops-compass-icon.png"
    stamp_png = tmp_path / "stamp-verified-cyan.png"
    shutil.copy2(src_png, stamp_png)
    cert_pdf = tmp_path / "cert_stamped.pdf"
    cert_res = branding.compile_dynamic_template(
        "qa_audit_certificate",
        str(cert_pdf),
        "SpatialOps",
        payload={
            "certificate_id": "CERT-STAMP-01",
            "status": "VERIFIED",
            "verified_stamp_path": str(stamp_png),
        },
        created_at="2026-12-26T00:00:00Z",
        font_paths=font_paths,
    )
    assert cert_res["status"] == "PASS"
    assert cert_pdf.is_file() and cert_pdf.stat().st_size > 1000
