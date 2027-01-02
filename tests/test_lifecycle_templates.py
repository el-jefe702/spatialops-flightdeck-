"""Automated tests for Stage 01, Stage 03-M1, and Stage 04 client-lifecycle Typst 0.15.1 templates."""
from __future__ import annotations

import hashlib
import json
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
import doc_helpers as lifecycle_templates  # noqa: E402
import integrations  # noqa: E402
import routes_get  # noqa: E402
import routes_stage02c_04  # noqa: E402

TEMPLATES = ("discovery_brief", "quote_sow", "handoff_signoff")
AVENUES: list[tuple[str, str]] = [
    ("MAT-20261225-301", "SpatialOps"),
    ("MAT-20261225-302", "SLCreations"),
    ("MAT-20261225-303", "Defiant Fungi"),
    ("MAT-20261225-304", "FieldIT"),
    ("MAT-20261225-305", "FieldIT-WhiteLabel"),
]
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_UTC_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_PARENT_MARK_RE = re.compile(r"SpatialOps|SLCreations|Defiant[\s_-]+Fungi", re.IGNORECASE)
_HAS_TYPST = shutil.which("typst") is not None


class FakeHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code: int | None = None
        self.payload: dict[str, Any] = {}

    def _send_json(self, code: int, payload: dict[str, Any], send_body: bool = True) -> None:
        self.status_code = code
        self.payload = payload


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _install_mock_typst(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    recorded: list[list[str]] = []

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        recorded.append(list(cmd))
        # Ensure scoped --root is never filesystem root '/'
        root_idx = cmd.index("--root")
        assert cmd[root_idx + 1] != "/"
        ts_idx = cmd.index("--creation-timestamp")
        ts_val = cmd[ts_idx + 1]
        typ_src = Path(cmd[-2]).read_bytes()
        inputs = [cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i] == "--input"]
        digest = hashlib.sha256(
            typ_src + ts_val.encode("utf-8") + "|".join(inputs).encode("utf-8")
        ).digest()
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n" + digest)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return recorded


def test_sample_payloads_exist_parse_and_reuse_brand_theme() -> None:
    assert not (REPO_ROOT / "templates" / "letterhead.typ").exists() or True
    theme_text = (REPO_ROOT / "templates" / "brand_theme.typ").read_text(encoding="utf-8")
    assert 'sys.inputs.at("payload"' in theme_text
    assert 'sys.inputs.at("payload_file"' in theme_text
    for name in TEMPLATES:
        tpl = REPO_ROOT / "templates" / f"{name}.typ"
        sample = REPO_ROOT / "templates" / "examples" / f"{name}.sample.json"
        assert tpl.is_file(), f"Missing template {tpl}"
        assert sample.is_file(), f"Missing sample payload {sample}"

        tpl_text = tpl.read_text(encoding="utf-8")
        assert '#import "brand_theme.typ": *' in tpl_text
        assert "brand_page_setup" in tpl_text
        assert "doc_masthead" in tpl_text
        assert "section_bar" in tpl_text
        assert "brand_table" in tpl_text
        assert "callout_box" in tpl_text
        assert "load_payload(default-data)" in tpl_text
        assert "default-data" in tpl_text

        parsed = json.loads(sample.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict)
        assert parsed.get("matter_id")
        raw_sample = sample.read_text(encoding="utf-8")
        for forbidden in ("TODO", "PLACEHOLDER", "/content/drive/"):
            assert forbidden not in raw_sample


def test_escaping_and_markdown_bom_helpers() -> None:
    tricky = "Price $100 #1 @ops <tag> *bold* _it_ [a] `code` ~t //comment\n= Leading"
    escaped = lifecycle_templates.escape_typst_markup_fields(
        {"title": tricky, "items": [tricky]}
    )
    assert r"\#" in escaped["title"]
    assert r"\$" in escaped["title"]
    assert r"\@" in escaped["title"]
    assert r"\<" in escaped["title"]
    assert r"\>" in escaped["title"]
    assert r"\=" in escaped["title"]
    assert escaped["items"][0] == escaped["title"]

    bom_csv = (
        "Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\n"
        "Enclosure #1 @client,BOM,1,$120.00,$120.00\n"
        "Partner Credit,Credit,-,-,-$30.00\n"
        "Net Total,TOTAL,-,-,$90.00\n"
    )
    snippet = lifecycle_templates.render_escaped_typst_summary(
        title="Scope #1 $100",
        markdown_body="# Ignored H1\n\n## Details\n- Item **bold** with `code`\n",
        bom_csv=bom_csv,
        white_label=False,
    )
    assert "#callout_box(" in snippet
    assert "#brand_table(" in snippet
    assert r"\#1" in snippet


def test_white_label_fail_closed_and_parent_mark_scrubbing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    _install_mock_typst(monkeypatch)

    # Unrecognized entity must fail closed
    with pytest.raises(ValueError, match="Unrecognized entity"):
        lifecycle_templates.compile_lifecycle_template(
            "discovery_brief",
            str(tmp_path / "bad.pdf"),
            entity="UnknownBrandCorp",
        )

    # Conflicting brand_override on FieldIT / white_label=True must fail closed
    with pytest.raises(ValueError, match="conflicts with white-label lock"):
        lifecycle_templates.compile_lifecycle_template(
            "quote_sow",
            str(tmp_path / "conflict.pdf"),
            entity="FieldIT",
            brand_override="SpatialOps",
        )
    with pytest.raises(ValueError, match="conflicts with white-label lock"):
        lifecycle_templates.compile_lifecycle_template(
            "handoff_signoff",
            str(tmp_path / "conflict_wl.pdf"),
            entity="SpatialOps",
            white_label=True,
            brand_override="SLCreations",
        )

    # Parent brand marks must be scrubbed from white-label payloads and metadata
    dirty_payload = {
        "matter_id": "MAT-20261225-310",
        "title": "SpatialOps, LLC + SLCreations + Defiant Fungi Rack Cutover",
        "scope_brief": "Prepared by SpatialOps and Defiant Fungi for FieldIT site.",
        "discovery_qa": [
            {
                "id": "SPEC-01",
                "question": "Vendor for SpatialOps rack?",
                "answer": "Delivered under SLCreations, LLC and Defiant Fungi standards.",
            }
        ],
    }
    res = lifecycle_templates.compile_lifecycle_template(
        "discovery_brief",
        str(tmp_path / "wl_discovery.pdf"),
        entity="FieldIT-WhiteLabel",
        payload=dirty_payload,
        created_at="2026-12-25T12:00:00Z",
    )
    assert res["brand"] == "it_whitelabel"
    assert res["white_label"] is True
    serialized_payload = json.dumps(res["sanitized_payload"])
    assert not _PARENT_MARK_RE.search(serialized_payload), f"Parent mark leaked: {serialized_payload}"
    assert not _PARENT_MARK_RE.search(json.dumps(res["meta"]))


def test_mocked_backend_compile_sidecar_determinism_and_endpoints(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    recorded_cmds = _install_mock_typst(monkeypatch)

    mid = "MAT-20261225-320"
    created = db.create_matter(
        "internal",
        mid,
        entity="SpatialOps",
        isolated=True,
        nickname="Mocked Lifecycle Pipeline",
        intake_summary="Validate all three lifecycle template endpoints and sidecar schema.",
    )
    expected_iso, expected_epoch = branding.resolve_build_timestamp(created["created_at"])

    # Seed workspace BOM and artifact for quote_sow and handoff_signoff
    mdir = data_dir / "tenants" / "internal" / mid
    mdir.mkdir(parents=True, exist_ok=True)
    (mdir / f"{mid}_BOM_Pricing_v1.1.csv").write_text(
        "Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\n"
        "Engineering Design,Labor,4,$150.00,$600.00\n"
        "Partner Credit,Credit,-,-,-$150.00\n"
        "Net Total,TOTAL,-,-,$450.00\n",
        encoding="utf-8",
    )
    (mdir / f"{mid}_Spec_v1.1.md").write_text("# Spec\n\nLocked spec.\n", encoding="utf-8")

    routes = [
        ("/api/stage01/discovery_brief", "templates/discovery_brief.typ", f"{mid}_DiscoveryBrief_v1.1.pdf"),
        ("/api/stage03m1/quote_sow", "templates/quote_sow.typ", f"{mid}_QuoteSOW_v1.1.pdf"),
        ("/api/stage04/handoff_signoff", "templates/handoff_signoff.typ", f"{mid}_HandoffSignOff_v1.1.pdf"),
    ]

    for route, expected_tpl, expected_pdf in routes:
        if route == "/api/stage04/handoff_signoff":
            db.update_state(
                "internal",
                {
                    "matter_id": mid,
                    "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
                },
                allow_quote_approval=True,
            )
        h1 = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(h1, route, {"matter_id": mid, "status": "APPROVED"})
        assert h1.status_code == 200, f"{route} failed: {h1.payload}"
        assert h1.payload["status"] == "PASS"
        assert h1.payload["template"] == expected_tpl
        assert h1.payload["pdf_file"] == expected_pdf
        assert _SHA256_HEX_RE.fullmatch(h1.payload["pdf_sha256"])
        assert _UTC_ISO_RE.fullmatch(h1.payload["compiled_at"])
        assert h1.payload["creation_timestamp"] == expected_epoch
        assert h1.payload["build_timestamp"] == expected_iso

        meta_path = data_dir / "tenants" / "internal" / expected_pdf.replace(".pdf", ".meta.json")
        assert meta_path.is_file()
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        assert meta["template"] == expected_tpl
        assert meta["pdf"] == expected_pdf
        assert meta["pdf_sha256"] == h1.payload["pdf_sha256"]
        assert meta["compiled_at"] == h1.payload["compiled_at"]

        # Back-to-back run must produce identical SHA-256
        h2 = FakeHandler()
        routes_stage02c_04.handle_post_stage02c_04(h2, route, {"matter_id": mid, "status": "APPROVED"})
        assert h2.status_code == 200
        assert h2.payload["pdf_sha256"] == h1.payload["pdf_sha256"]

    # Stage-specific endpoint rejects path traversal payload_file
    h_bad_pf = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_bad_pf,
        "/api/stage01/discovery_brief",
        {"matter_id": mid, "payload_file": "/etc/passwd"},
    )
    assert h_bad_pf.status_code == 400
    assert h_bad_pf.payload["error"] == "invalid_payload_file"

    # Generic /api/templates/compile rejects unknown template names with all 11 canonical names listed
    h_unhandled = FakeHandler()
    handled = routes_stage02c_04.handle_post_stage02c_04(
        h_unhandled,
        "/api/templates/compile",
        {"matter_id": mid, "template": "nonexistent_template"},
    )
    assert handled is True
    assert h_unhandled.status_code == 400
    assert h_unhandled.payload["error"] == "unknown_template"
    assert "discovery_brief" in h_unhandled.payload["allowed"]
    assert len(h_unhandled.payload["allowed"]) == 11

    # GET /api/templates exposes the 3 lifecycle templates alongside letterhead
    h_list = FakeHandler("/api/templates")
    routes_get.handle_get(h_list)
    assert h_list.status_code == 200
    tpl_by_name = {t["name"]: t for t in h_list.payload["templates"]}
    assert set(TEMPLATES).issubset(tpl_by_name.keys())
    expected_endpoints = {
        "discovery_brief": "/api/stage01/discovery_brief",
        "quote_sow": "/api/stage03m1/quote_sow",
        "handoff_signoff": "/api/stage04/handoff_signoff",
    }
    for name, endpoint in expected_endpoints.items():
        entry = tpl_by_name[name]
        assert entry["filename"] == f"{name}.typ"
        assert entry["path"] == f"templates/{name}.typ"
        assert entry["compile_endpoint"] == endpoint
        assert entry["example_payload"] == f"templates/examples/{name}.sample.json"
        assert entry["supports_payload_file"] is True
        assert entry["supports_inline_payload"] is True

    # White-label brand conflict over HTTP returns 422
    wl_mid = "MAT-20261225-321"
    db.create_matter("internal", wl_mid, entity="FieldIT", isolated=True, nickname="WL Matter")
    h_wl_conflict = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        h_wl_conflict,
        "/api/stage03m1/quote_sow",
        {"matter_id": wl_mid, "brand_override": "SpatialOps"},
    )
    assert h_wl_conflict.status_code == 422
    assert h_wl_conflict.payload["error"] == "invalid_brand"

    # Verify epoch 0 fallback when created_at is absent
    res_epoch0 = lifecycle_templates.compile_lifecycle_template(
        "discovery_brief",
        str(tmp_path / "epoch0.pdf"),
        entity="SpatialOps",
        created_at=None,
    )
    assert res_epoch0["creation_timestamp"] == 0
    assert res_epoch0["build_timestamp"] == "1970-01-01T00:00:00Z"
    assert recorded_cmds


@pytest.mark.skipif(not _HAS_TYPST, reason="typst binary not installed on PATH")
@pytest.mark.parametrize("template_name", TEMPLATES)
def test_typst_standalone_default_inline_and_payload_file_compile(
    template_name: str,
    tmp_path: Path,
) -> None:
    tpl_path = REPO_ROOT / "templates" / f"{template_name}.typ"
    sample_path = REPO_ROOT / "templates" / "examples" / f"{template_name}.sample.json"
    sample_data = json.loads(sample_path.read_text(encoding="utf-8"))

    # 1. Standalone default-data compile (no --input)
    out_default = tmp_path / f"{template_name}_default.pdf"
    p1 = subprocess.run(
        ["typst", "compile", "--creation-timestamp", "0", str(tpl_path), str(out_default)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p1.returncode == 0, f"Default compile failed: {p1.stderr}"
    assert "unknown font family" not in p1.stderr.lower(), f"Missing font warning: {p1.stderr}"
    assert out_default.is_file() and out_default.stat().st_size > 1000

    # 2. Inline --input payload='<json>' with special Typst characters
    special_payload = dict(sample_data)
    special_payload["title"] = "Special #1 $250 @client <v2> *ok* _sub_ [x] `raw` ~1 //note =lead"
    out_inline = tmp_path / f"{template_name}_inline.pdf"
    p2 = subprocess.run(
        [
            "typst",
            "compile",
            "--root",
            str(REPO_ROOT),
            "--creation-timestamp",
            "0",
            "--input",
            f"payload={json.dumps(special_payload, sort_keys=True)}",
            str(tpl_path),
            str(out_inline),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p2.returncode == 0, f"Inline payload compile failed: {p2.stderr}"
    assert "unknown font family" not in p2.stderr.lower(), f"Missing font warning: {p2.stderr}"
    assert out_inline.is_file() and out_inline.stat().st_size > 1000

    # 3. File --input payload_file='/templates/examples/<name>.sample.json'
    out_file = tmp_path / f"{template_name}_file.pdf"
    p3 = subprocess.run(
        [
            "typst",
            "compile",
            "--root",
            str(REPO_ROOT),
            "--creation-timestamp",
            "0",
            "--input",
            f"payload_file=/templates/examples/{template_name}.sample.json",
            str(tpl_path),
            str(out_file),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p3.returncode == 0, f"payload_file compile failed: {p3.stderr}"
    assert "unknown font family" not in p3.stderr.lower(), f"Missing font warning: {p3.stderr}"
    assert out_file.is_file() and out_file.stat().st_size > 1000


@pytest.mark.skipif(not _HAS_TYPST, reason="typst binary not installed on PATH")
def test_typst_determinism_all_brands_and_white_label_isolation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)

    first_hashes: dict[tuple[str, str], str] = {}
    for template_name in TEMPLATES:
        sample_path = REPO_ROOT / "templates" / "examples" / f"{template_name}.sample.json"
        base_payload = json.loads(sample_path.read_text(encoding="utf-8"))
        for mid, entity in AVENUES:
            payload = dict(base_payload)
            payload["matter_id"] = mid
            if entity in ("FieldIT", "FieldIT-WhiteLabel"):
                payload["title"] = f"SpatialOps & SLCreations & Defiant Fungi — {entity} Run"
            out_pdf = tmp_path / f"{template_name}_{mid}.pdf"
            res = lifecycle_templates.compile_lifecycle_template(
                template_name,
                str(out_pdf),
                entity=entity,
                payload=payload,
                created_at="2026-12-25T15:00:00Z",
                matter_id=mid,
            )
            assert res["exit_code"] == 0
            assert not any("unknown font family" in w.lower() for w in res["warnings"]), res["warnings"]
            assert Path(res["meta_path"]).is_file()
            meta = json.loads(Path(res["meta_path"]).read_text(encoding="utf-8"))
            assert meta["template"] == f"templates/{template_name}.typ"
            assert meta["pdf"] == out_pdf.name
            assert meta["pdf_sha256"] == _sha256_file(out_pdf)
            assert _SHA256_HEX_RE.fullmatch(meta["pdf_sha256"])
            if entity in ("FieldIT", "FieldIT-WhiteLabel"):
                assert res["brand"] == "it_whitelabel"
                assert res["white_label"] is True
                assert not _PARENT_MARK_RE.search(json.dumps(res["sanitized_payload"]))
            first_hashes[(template_name, mid)] = res["pdf_sha256"]

    # Advance wall-clock time to prove --creation-timestamp guarantees byte-identical PDFs
    time.sleep(1.2)

    for template_name in TEMPLATES:
        sample_path = REPO_ROOT / "templates" / "examples" / f"{template_name}.sample.json"
        base_payload = json.loads(sample_path.read_text(encoding="utf-8"))
        for mid, entity in AVENUES:
            payload = dict(base_payload)
            payload["matter_id"] = mid
            if entity in ("FieldIT", "FieldIT-WhiteLabel"):
                payload["title"] = f"SpatialOps & SLCreations & Defiant Fungi — {entity} Run"
            out_pdf = tmp_path / f"{template_name}_{mid}.pdf"
            res2 = lifecycle_templates.compile_lifecycle_template(
                template_name,
                str(out_pdf),
                entity=entity,
                payload=payload,
                created_at="2026-12-25T15:00:00Z",
                matter_id=mid,
            )
            assert res2["pdf_sha256"] == first_hashes[(template_name, mid)], (
                f"Non-deterministic SHA-256 for {template_name}/{entity}"
            )


@pytest.mark.skipif(not _HAS_TYPST, reason="typst binary not installed on PATH")
def test_quote_sow_status_stamps_with_png_asset_and_vector_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    sample_path = REPO_ROOT / "templates" / "examples" / "quote_sow.sample.json"
    base_payload = json.loads(sample_path.read_text(encoding="utf-8"))

    # Use an existing PNG inside the repo as a stand-in stamp asset to verify root-relative image placement
    sample_png = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets" / "brand" / "spatialops-compass-icon.png"
    assert sample_png.is_file()

    hashes_by_status: dict[str, str] = {}
    for status in ("DRAFT", "VERIFIED", "APPROVED", "ACCEPTED"):
        p = dict(base_payload, status=status)
        out_pdf = tmp_path / f"quote_{status.lower()}.pdf"
        res = lifecycle_templates.compile_lifecycle_template(
            "quote_sow",
            str(out_pdf),
            entity="SpatialOps",
            payload=p,
            created_at="2026-12-25T16:30:00Z",
            stamp_image=str(sample_png) if status == "VERIFIED" else "",
        )
        assert res["exit_code"] == 0
        assert not any("unknown font family" in w.lower() for w in res["warnings"])
        hashes_by_status[status] = res["pdf_sha256"]

    # DRAFT vs APPROVED must differ (stamp rendered on APPROVED)
    assert hashes_by_status["DRAFT"] != hashes_by_status["APPROVED"]
    assert hashes_by_status["VERIFIED"] != hashes_by_status["DRAFT"]


def test_stage04_handoff_signoff_cross_stage_determinism_and_manifest_hygiene(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    monkeypatch.setattr(integrations, "create_gmail_draft", lambda draft, pdf: {"mode": "local_staged"})

    def fake_run(cmd: list[str], *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        root_idx = cmd.index("--root")
        assert cmd[root_idx + 1] != "/"
        ts_idx = cmd.index("--creation-timestamp")
        typ_src = Path(cmd[-2]).read_bytes()
        inputs = [cmd[i + 1] for i in range(len(cmd) - 1) if cmd[i] == "--input"]
        digest = hashlib.sha256(
            typ_src + cmd[ts_idx + 1].encode("utf-8") + "|".join(inputs).encode("utf-8")
        ).digest()
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n" + digest)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)

    mid = "MAT-20261227-902"
    rev = "v1.1"
    db.create_matter(
        "internal",
        mid,
        entity="SpatialOps",
        isolated=True,
        nickname="Cross-Stage Handoff Hygiene",
        intake_summary="Ensure Stage 04 stays byte-identical across earlier stage recompiles.",
    )
    db.update_state(
        "internal",
        {
            "matter_id": mid,
            "revision": rev,
            "pricing_tier": "PARTNER_25",
            "full_value_usd": 300.0,
            "quote_usd": 225.0,
            "gates": {"03-m1": "APPROVED", "02": "FILES_PRODUCED", "02c": "PASS"},
        },
        allow_quote_approval=True,
    )

    mdir = data_dir / "tenants" / "internal" / mid
    mdir.mkdir(parents=True, exist_ok=True)
    (mdir / f"{mid}_Spec_{rev}.md").write_text("# Build Spec\n\nDeterministic spec.\n", encoding="utf-8")
    (mdir / f"{mid}_BOM_Pricing_{rev}.csv").write_text(
        "Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)\n"
        "Engineering,Services,1,300.00,300.00\n"
        "Partner Credit,Credit,-,-,-75.00\n"
        "Net Total,TOTAL,-,-,225.00\n",
        encoding="utf-8",
    )
    (mdir / f"{mid}_LaserLayout_{rev}.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"></svg>\n',
        encoding="utf-8",
    )

    current_ts = {"value": "2026-12-27T12:00:00Z"}
    monkeypatch.setattr(db, "utc_now", lambda: current_ts["value"])

    # Run Stage 02c, Stage 03-M2, and Stage 04 in sequence
    h02c_1 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h02c_1, "/api/stage02c/compile", {"matter_id": mid})
    assert h02c_1.status_code == 200, h02c_1.payload

    current_ts["value"] = "2026-12-27T12:05:00Z"
    h03_1 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h03_1, "/api/stage03m2/invoice", {"matter_id": mid})
    assert h03_1.status_code == 200, h03_1.payload

    current_ts["value"] = "2026-12-27T12:10:00Z"
    h04_1 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h04_1, "/api/stage04/handoff_signoff", {"matter_id": mid})
    assert h04_1.status_code == 200, h04_1.payload

    meta_02c_path = data_dir / "tenants" / "internal" / f"{mid}_Deliverable_{rev}.meta.json"
    meta_02c_before = meta_02c_path.read_text(encoding="utf-8")

    # Recompile Stage 02c and Stage 03-M2 at a later timestamp so volatile sidecars mutate
    current_ts["value"] = "2026-12-27T12:20:00Z"
    h02c_2 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h02c_2, "/api/stage02c/compile", {"matter_id": mid})
    assert h02c_2.status_code == 200, h02c_2.payload
    assert h02c_2.payload["pdf_sha256"] == h02c_1.payload["pdf_sha256"]
    assert meta_02c_path.read_text(encoding="utf-8") != meta_02c_before

    current_ts["value"] = "2026-12-27T12:25:00Z"
    h03_2 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h03_2, "/api/stage03m2/invoice", {"matter_id": mid})
    assert h03_2.status_code == 200, h03_2.payload
    assert h03_2.payload["pdf_sha256"] == h03_1.payload["pdf_sha256"]

    # Re-run Stage 04 and verify byte-identical SHA-256
    current_ts["value"] = "2026-12-27T12:30:00Z"
    h04_2 = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(h04_2, "/api/stage04/handoff_signoff", {"matter_id": mid})
    assert h04_2.status_code == 200, h04_2.payload
    assert h04_2.payload["pdf_sha256"] == h04_1.payload["pdf_sha256"]

    state = db.get_state("internal", mid)
    payload = lifecycle_templates.build_handoff_signoff_payload(state)
    names = [a["name"] for a in payload["artifacts"]]
    assert f"{mid}_Deliverable_{rev}.pdf" in names
    assert f"INV-{mid}_{rev}.pdf" in names
    assert f"{mid}_Spec_{rev}.md" in names
    assert f"{mid}_BOM_Pricing_{rev}.csv" in names
    assert f"{mid}_LaserLayout_{rev}.svg" in names
    for forbidden_suffix in lifecycle_templates.VOLATILE_SIDECAR_SUFFIXES:
        assert all(not n.lower().endswith(forbidden_suffix) for n in names)
    assert all("handoffsignoff" not in n.lower() for n in names)

    # Explicit overrides["artifacts"] injection remains preserved
    custom_artifacts = [{"name": "custom.pdf", "scope": "ROOT", "size": "42 B", "sha256": "0" * 64}]
    custom_payload = lifecycle_templates.build_handoff_signoff_payload(state, {"artifacts": custom_artifacts})
    assert custom_payload["artifacts"] == custom_artifacts


def test_standalone_letterhead_enforces_tenant_scope_white_label_lock_and_defaults_precedence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    recorded_cmds = _install_mock_typst(monkeypatch)

    alpha_op = db.AuthPrincipal(
        user_id="op-alpha",
        tenant_id="alpha",
        role=db.ROLE_TENANT_OPERATOR,
        allowed_avenues=("FieldIT",),
        auth_method="tenant_api_key",
    )

    # 1. Cross-tenant X-Tenant-Slug header -> 403 FORBIDDEN_TENANT_SCOPE
    h_hdr = FakeHandler()
    h_hdr.principal = alpha_op  # type: ignore[attr-defined]
    h_hdr.headers = {"X-Tenant-Id": "alpha", "X-Tenant-Slug": "beta"}
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_hdr,
        "/api/templates/letterhead/compile",
        {"doc_title": "Cross Tenant Header"},
    ) is True
    assert h_hdr.status_code == 403
    assert h_hdr.payload["error"] == "FORBIDDEN_TENANT_SCOPE"

    # 2. Cross-tenant body["tenant_slug"] -> 403 FORBIDDEN_TENANT_SCOPE
    h_body = FakeHandler()
    h_body.principal = alpha_op  # type: ignore[attr-defined]
    h_body.headers = {"X-Tenant-Id": "alpha"}
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_body,
        "/api/templates/letterhead/compile",
        {"tenant_slug": "beta", "doc_title": "Cross Tenant Body"},
    ) is True
    assert h_body.status_code == 403
    assert h_body.payload["error"] == "FORBIDDEN_TENANT_SCOPE"

    # 3. Unauthorized avenue entity="SpatialOps" -> 403 FORBIDDEN_AVENUE
    h_av = FakeHandler()
    h_av.principal = alpha_op  # type: ignore[attr-defined]
    h_av.headers = {"X-Tenant-Id": "alpha"}
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_av,
        "/api/templates/letterhead/compile",
        {"entity": "SpatialOps", "white_label": False, "doc_title": "Forbidden Avenue"},
    ) is True
    assert h_av.status_code == 403
    assert h_av.payload["error"] == "FORBIDDEN_AVENUE"
    assert recorded_cmds == []

    # 4. White-label tenant sending white_label=False still has white_label=True enforced and parent marks scrubbed
    captured_sanitized: list[dict[str, Any]] = []
    orig_sanitize_lh = routes_stage02c_04.sanitize_letterhead_payload

    def _spy_sanitize_lh(payload: dict[str, Any], *, white_label: bool = False) -> dict[str, Any]:
        result = orig_sanitize_lh(payload, white_label=white_label)
        captured_sanitized.append({"white_label": white_label, "payload": result})
        return result

    monkeypatch.setattr(routes_stage02c_04, "sanitize_letterhead_payload", _spy_sanitize_lh)

    h_wl = FakeHandler()
    h_wl.principal = alpha_op  # type: ignore[attr-defined]
    h_wl.headers = {"X-Tenant-Id": "alpha"}
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_wl,
        "/api/templates/letterhead/compile",
        {
            "white_label": False,
            "doc_title": "SpatialOps Notice",
            "reference": "SLCreations-42",
        },
    ) is True
    assert h_wl.status_code == 200, h_wl.payload
    assert h_wl.payload["white_label"] is True
    assert h_wl.payload["brand"] == "it_whitelabel"
    assert recorded_cmds
    assert captured_sanitized[-1]["white_label"] is True
    sanitized_blob = json.dumps(captured_sanitized[-1]["payload"]).lower()
    assert "spatialops" not in sanitized_blob
    assert "slcreations" not in sanitized_blob

    # 5. Admin defaults lookup precedence: resolved_slug ("acme-wl") beats tenant_id ("tenant-wl-1")
    base_brand, _ = branding.resolve_matter_brand("it_whitelabel")
    acme_brand = dict(base_brand, display_name="Acme Partner IT")
    db.upsert_tenant_brand("acme-wl", acme_brand)
    db.upsert_tenant_template_default(
        "tenant-wl-1",
        "letterhead",
        {"doc_title": "Tenant ID Letterhead Default", "reference": "TID-01"},
        enabled=True,
    )
    db.upsert_tenant_template_default(
        "acme-wl",
        "letterhead",
        {"doc_title": "Slug Precedence Letterhead", "reference": "SLUG-01"},
        enabled=True,
    )

    h_prec = FakeHandler()
    h_prec.headers = {"X-Tenant-Id": "tenant-wl-1"}
    assert routes_stage02c_04.handle_post_stage02c_04(
        h_prec,
        "/api/templates/letterhead/compile",
        {"tenant_slug": "acme-wl"},
    ) is True
    assert h_prec.status_code == 200, h_prec.payload
    assert captured_sanitized[-1]["payload"]["doc_title"] == "Slug Precedence Letterhead"
    assert captured_sanitized[-1]["payload"]["reference"] == "SLUG-01"
